"""`python -m gah_evals.modality` 命令行主入口。"""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from pathlib import Path
import sys

from .godot_io import extract_scene_spec_from_files
from .scene_spec import dump_scene_spec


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
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """解析命令行参数并执行对应子命令。"""
    args = build_parser().parse_args(argv)
    if args.command == "extract":
        spec = extract_scene_spec_from_files(args.tscn, args.meta)
        dump_scene_spec(spec, args.out)
        return 0
    print(f"未知子命令：{args.command}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
