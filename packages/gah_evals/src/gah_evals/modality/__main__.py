"""`python -m gah_evals.modality` 命令行主入口。"""

from __future__ import annotations

import argparse
from collections.abc import Sequence
import json
from pathlib import Path
import sys

from .godot_io import extract_scene_spec_from_files
from .runs import (
    DEFAULT_CONDITIONS,
    DEFAULT_FLASH_REPEATS,
    DEFAULT_PROTOCOL_REL_PATH,
    DEFAULT_REPEATS,
    DEFAULT_SCENE_IDS,
    audit_transcript,
    load_forbidden_substrings_from_protocol,
    plan_runs,
    write_runs_csv,
)
from .scene_spec import dump_scene_spec, load_scene_spec

_REPO_ROOT: Path = Path(__file__).resolve().parents[5]


def _ensure_monorepo_sibling_paths() -> None:
    """在单仓本地以 `-m gah_evals.modality` 直接调用时，按需挂载同级子包源码路径。"""
    packages_root = Path(__file__).resolve().parents[4]
    for sibling in ("gah_core", "gah_ir", "gah_ue"):
        cand = packages_root / sibling / "src"
        cand_str = str(cand)
        if cand.is_dir() and cand_str not in sys.path:
            sys.path.append(cand_str)


def build_parser() -> argparse.ArgumentParser:
    """构建 `gah_evals.modality` 命令行参数解析器。"""
    parser = argparse.ArgumentParser(
        prog="python -m gah_evals.modality",
        description="跨引擎输入模态评估与引擎无关场景规格（SceneSpec）命令行工具。",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    extract_parser = subparsers.add_parser(
        "extract",
        help="从 Godot 人工锁定白模 .tscn 与场景元数据 JSON 提取生成引擎无关 .scene.json。",
    )
    extract_parser.add_argument(
        "--tscn",
        required=True,
        type=Path,
        help="人工白模 .tscn 文件路径。",
    )
    extract_parser.add_argument(
        "--meta",
        required=True,
        type=Path,
        help="附带出处溯源的场景元数据 .meta.json 文件路径。",
    )
    extract_parser.add_argument(
        "--out",
        required=True,
        type=Path,
        help="输出引擎无关场景规格 .scene.json 文件路径。",
    )

    build_ue_parser = subparsers.add_parser(
        "build-ue",
        help="由 .scene.json 生成 UE 5.8 带三级锁标签白模构建脚本，或加 --live 在线构建并闭环核验。",
    )
    build_ue_parser.add_argument(
        "--scene",
        required=True,
        type=Path,
        help="输入引擎无关场景规格 .scene.json 文件路径。",
    )
    build_ue_parser.add_argument(
        "--prefix",
        required=True,
        type=str,
        help="实验分区标签前缀（生成 UEH_Studio_<prefix> 标签）。",
    )
    build_ue_parser.add_argument(
        "--origin-cm",
        nargs=3,
        type=float,
        default=(0.0, 0.0, 0.0),
        metavar=("X", "Y", "Z"),
        help="实验分区在 UE 世界坐标系中的原点偏移（厘米，默认 0 0 0）。",
    )
    build_ue_parser.add_argument(
        "--live",
        action="store_true",
        help="连接在线 UE 5.8 (127.0.0.1:30010) 执行白模构建、导出观测值并打印指标审计 JSON。",
    )

    prepare_parser = subparsers.add_parser(
        "prepare",
        help="按场景规格、输入条件（a/b/c/d）与目标引擎（ue/godot）一键生成单场实验输入材料。",
    )
    prepare_parser.add_argument(
        "--scene",
        required=True,
        type=Path,
        help="输入引擎无关场景规格 .scene.json 文件路径。",
    )
    prepare_parser.add_argument(
        "--condition",
        required=True,
        choices=("a_text", "b_sketch_png", "c_primitives", "d_engine_sync"),
        help="实验输入条件：a_text | b_sketch_png | c_primitives | d_engine_sync。",
    )
    prepare_parser.add_argument(
        "--engine",
        required=True,
        choices=("ue", "godot"),
        help="目标引擎：ue | godot。",
    )
    prepare_parser.add_argument(
        "--out-dir",
        required=True,
        type=Path,
        help="本场输入材料输出目录。",
    )
    prepare_parser.add_argument(
        "--origin-cm",
        nargs=3,
        type=float,
        default=None,
        metavar=("X", "Y", "Z"),
        help="可选：UE 世界坐标系实验分区原点偏移（厘米）。未指定时 c_primitives 默认 0 0 0，d_engine_sync 使用场景默认分区原点。",
    )
    prepare_parser.add_argument(
        "--prefix",
        type=str,
        default=None,
        help="可选：UE 实验分区标签前缀（未指定时 cyber_vault 默认 Vault，tingyu_courtyard 默认 Tingyu）。",
    )

    plan_parser = subparsers.add_parser(
        "plan-runs",
        help="按固定随机种子生成跨场景、跨条件、多重复与对照模型的确定性实验排程 CSV。",
    )
    plan_parser.add_argument(
        "--engine",
        required=True,
        choices=("ue", "godot"),
        help="目标实验引擎：ue | godot。",
    )
    plan_parser.add_argument(
        "--seed",
        type=int,
        default=2026,
        help="确定性随机打乱种子（默认 2026）。",
    )
    plan_parser.add_argument(
        "--out",
        required=True,
        type=Path,
        help="输出运行排程 CSV 文件路径。",
    )
    plan_parser.add_argument(
        "--scenes",
        nargs="+",
        default=list(DEFAULT_SCENE_IDS),
        help="参与排程的场景 ID 列表（默认 cyber_vault tingyu_courtyard）。",
    )
    plan_parser.add_argument(
        "--conditions",
        nargs="+",
        default=list(DEFAULT_CONDITIONS),
        help="参与排程的输入条件列表（默认 a_text b_sketch_png c_primitives d_engine_sync）。",
    )
    plan_parser.add_argument(
        "--repeats",
        type=int,
        default=DEFAULT_REPEATS,
        help="主模型 inherit 每格重复次数（默认 3）。",
    )
    plan_parser.add_argument(
        "--flash-repeats",
        type=int,
        default=DEFAULT_FLASH_REPEATS,
        help="对照模型 flash 每格重复次数（默认 1）。",
    )

    audit_parser = subparsers.add_parser(
        "audit",
        help="依据受试书面协议禁读路径清单审计子会话 transcript.jsonl 的工具调用合规性。",
    )
    audit_parser.add_argument(
        "--transcript",
        required=True,
        type=Path,
        help="待审计的受试子会话 transcript.jsonl 文件路径。",
    )
    audit_parser.add_argument(
        "--protocol",
        type=Path,
        default=None,
        help="受试书面协议 Markdown 文件路径（默认使用仓库 docs/experiments/modality_protocol_v1.md）。",
    )
    audit_parser.add_argument(
        "--forbidden",
        action="append",
        default=None,
        help="可选：额外追加的禁读路径或子串（可重复传入，用于隔离其他运行的输出目录）。",
    )
    audit_parser.add_argument(
        "--no-fail-on-violation",
        action="store_true",
        help="可选：即便检出违规也返回退出码 0（仍完整打印审计 JSON）。",
    )

    judge_parser = subparsers.add_parser(
        "judge",
        help="批量裁判指定引擎的运行目录（支持 run_meta.json 布局与历史 Godot 归档布局），输出确定性 judged JSON。",
    )
    judge_parser.add_argument(
        "--engine",
        required=True,
        choices=("ue", "godot"),
        help="待裁判的目标引擎：ue | godot。",
    )
    judge_parser.add_argument(
        "--runs-root",
        required=True,
        type=Path,
        help="包含各运行子目录的根目录路径。",
    )
    judge_parser.add_argument(
        "--out",
        required=True,
        type=Path,
        help="输出确定性已裁判 JSON 文件路径。",
    )
    judge_parser.add_argument(
        "--scenes-dir",
        type=Path,
        default=None,
        help="可选：引擎无关 .scene.json 场景规格目录（默认 packages/gah_evals/scenes）。",
    )
    judge_parser.add_argument(
        "--provenance-note",
        type=str,
        default=None,
        help="可选：附加至本批运行的来源与重判口径说明（如“来自 v0.5.1 旧运行，按新口径重判”）。",
    )

    report_parser = subparsers.add_parser(
        "report",
        help="合并一个或多个 judged JSON 文件，生成严格确定性、可逐字节复现的 Markdown 与 JSON 汇总报告。",
    )
    report_parser.add_argument(
        "--judged",
        required=True,
        nargs="+",
        type=Path,
        help="一个或多个已裁判 JSON 文件路径（支持合并 UE 与 Godot 跨引擎汇总）。",
    )
    report_parser.add_argument(
        "--out-md",
        required=True,
        type=Path,
        help="输出简体中文 Markdown 报告文件路径。",
    )
    report_parser.add_argument(
        "--out-json",
        required=True,
        type=Path,
        help="输出确定性结构化 JSON 报告文件路径。",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """解析命令行参数并执行对应子命令。"""
    args = build_parser().parse_args(argv)
    if args.command == "extract":
        spec = extract_scene_spec_from_files(args.tscn, args.meta)
        dump_scene_spec(spec, args.out)
        return 0
    if args.command == "build-ue":
        _ensure_monorepo_sibling_paths()
        from .ue_builder import build_ue_graybox_script, run_ue_graybox_live

        spec = load_scene_spec(args.scene)
        origin_cm = (
            float(args.origin_cm[0]),
            float(args.origin_cm[1]),
            float(args.origin_cm[2]),
        )
        if args.live:
            summary = run_ue_graybox_live(
                spec,
                prefix=args.prefix,
                origin_cm=origin_cm,
            )
            sys.stdout.write(json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
            return 0
        script = build_ue_graybox_script(
            spec,
            prefix=args.prefix,
            origin_cm=origin_cm,
        )
        sys.stdout.write(script if script.endswith("\n") else script + "\n")
        return 0
    if args.command == "prepare":
        _ensure_monorepo_sibling_paths()
        from .conditions import prepare_condition_inputs

        spec = load_scene_spec(args.scene)
        origin_cm_opt = (
            (
                float(args.origin_cm[0]),
                float(args.origin_cm[1]),
                float(args.origin_cm[2]),
            )
            if args.origin_cm is not None
            else None
        )
        outputs = prepare_condition_inputs(
            spec,
            condition=args.condition,
            engine=args.engine,
            out_dir=args.out_dir,
            origin_cm=origin_cm_opt,
            prefix=args.prefix,
        )
        rendered_map = {k: str(v) for k, v in outputs.items()}
        sys.stdout.write(json.dumps(rendered_map, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
        return 0
    if args.command == "plan-runs":
        slots = plan_runs(
            engine=args.engine,
            scene_ids=list(args.scenes),
            conditions=list(args.conditions),
            repeats=args.repeats,
            flash_repeats=args.flash_repeats,
            seed=args.seed,
        )
        out_path = write_runs_csv(slots, args.out)
        summary = {
            "count": len(slots),
            "engine": args.engine,
            "out": str(out_path),
            "seed": args.seed,
        }
        sys.stdout.write(json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
        return 0
    if args.command == "audit":
        protocol_path = (
            args.protocol
            if args.protocol is not None
            else (_REPO_ROOT / DEFAULT_PROTOCOL_REL_PATH)
        )
        forbidden = load_forbidden_substrings_from_protocol(protocol_path)
        if args.forbidden:
            for extra in args.forbidden:
                if extra and extra not in forbidden:
                    forbidden.append(extra)
        report = audit_transcript(args.transcript, forbidden_substrings=forbidden)
        sys.stdout.write(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
        if not report["clean"] and not args.no_fail_on_violation:
            return 1
        return 0
    if args.command == "judge":
        _ensure_monorepo_sibling_paths()
        from .report import judge_runs_root, write_judged_json

        judged_runs = judge_runs_root(
            args.runs_root,
            engine=args.engine,
            scenes_dir=args.scenes_dir,
            provenance_note=args.provenance_note,
        )
        out_path = write_judged_json(judged_runs, args.out, engine=args.engine)
        summary = {
            "count": len(judged_runs),
            "engine": args.engine,
            "out": str(out_path),
        }
        sys.stdout.write(json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
        return 0
    if args.command == "report":
        _ensure_monorepo_sibling_paths()
        from .report import load_judged_runs, write_report_files

        judged_runs = load_judged_runs(args.judged)
        md_path, json_path = write_report_files(
            judged_runs,
            out_md=args.out_md,
            out_json=args.out_json,
        )
        summary = {
            "count": len(judged_runs),
            "out_json": str(json_path),
            "out_md": str(md_path),
        }
        sys.stdout.write(json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
        return 0
    print(f"未知子命令：{args.command}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
