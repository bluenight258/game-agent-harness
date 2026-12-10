"""`python -m gah_evals.modality` 命令行主入口。"""

from __future__ import annotations

import argparse
from collections.abc import Sequence
import json
from pathlib import Path
import sys

from .godot_io import extract_scene_spec_from_files
from .scene_spec import dump_scene_spec, load_scene_spec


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
    print(f"未知子命令：{args.command}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
