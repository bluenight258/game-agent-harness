"""多人匿名盲评拼图生成与排名汇总（含 Kendall 和谐系数 W）模块（`gah_evals.human.blind_eval`）。

核心职责：
1. `make_blind_pack`：接收 4 个输入条件的截图路径，先按条件名排序后以独立 `random.Random(seed)`
   确定性打乱为面板编号 `1` 到 `4`，使用 Pillow 统一缩放并拼接为 2x2 匿名四宫格 `quad.png`
   （仅标注编号 `1`、`2`、`3`、`4`，绝不泄露任何条件名或源路径），同时将映射密钥单独保存至
   `blind_key.json`。同一 `seed` 与输入下产出逐字节确定性一致。
2. `aggregate_ratings`：读取 `blind_key.json` 与多份真人评审 CSV（`rater_id,panel_no,rank`，
   `rank = 1` 为最好），严格校验每位评审对全部面板给出合法不重复排名 `1..n`，还原为原始条件名
   计算平均排名 `mean_rank` 与 Kendall 和谐系数 `kendall_w`；评审人数少于 3 时附加中文告警。
3. 支持 `python -m gah_evals.human.blind_eval pack` 与 `aggregate` 两条命令行子命令。
"""

from __future__ import annotations

import argparse
from collections.abc import Mapping, Sequence
import csv
import io
import json
from pathlib import Path
import random
import sys
from typing import Any

from PIL import Image, ImageDraw, ImageFont, ImageOps

__all__ = [
    "EXPECTED_PANEL_COUNT",
    "LOW_RATER_WARNING",
    "MIN_RECOMMENDED_RATERS",
    "RATING_CSV_COLUMNS",
    "SCHEMA_VERSION",
    "aggregate_ratings",
    "build_parser",
    "compute_kendall_w",
    "main",
    "make_blind_pack",
]

SCHEMA_VERSION: int = 1
EXPECTED_PANEL_COUNT: int = 4
MIN_RECOMMENDED_RATERS: int = 3
LOW_RATER_WARNING: str = "评审人数少于 3"
RATING_CSV_COLUMNS: tuple[str, ...] = ("rater_id", "panel_no", "rank")

_CANVAS_BG: tuple[int, int, int] = (18, 20, 24)
_CELL_BG: tuple[int, int, int] = (24, 26, 32)
_HEADER_BG: tuple[int, int, int] = (34, 38, 46)
_BORDER_COLOR: tuple[int, int, int] = (72, 78, 92)
_BADGE_BG: tuple[int, int, int] = (244, 246, 250)
_BADGE_FG: tuple[int, int, int] = (20, 22, 26)
_OUTER_PAD: int = 16
_GRID_GAP: int = 16
_HEADER_HEIGHT: int = 40
_MIN_CELL_SIDE: int = 128
_MAX_CELL_SIDE: int = 960


def _write_utf8_lf_json(path: Path, payload: Mapping[str, Any]) -> Path:
    """以 UTF-8 无 BOM、纯 LF 换行写出严格不允许 NaN/Inf 的 JSON 文件。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    rendered = json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    normalized = rendered.replace("\r\n", "\n").replace("\r", "\n")
    target.write_bytes(normalized.encode("utf-8"))
    return target


def _validate_non_empty_name(value: str, *, field_name: str) -> str:
    """校验非空名称字符串并去除首尾空白。"""
    if not isinstance(value, str):
        raise ValueError(f"{field_name} 必须为字符串，收到：{type(value).__name__}")
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{field_name} 不能为空。")
    return cleaned


def _validate_int_seed(seed: int) -> int:
    """校验随机种子必须为整数（排除 bool）。"""
    if isinstance(seed, bool) or not isinstance(seed, int):
        raise ValueError(f"seed 必须为整数，收到：{seed!r}")
    return seed


def _load_rgb_image(path: Path) -> Image.Image:
    """读取图像并确定性转换为不透明 RGB 图像，剥离一切元数据。"""
    if not path.is_file():
        raise FileNotFoundError(f"未找到条件图像文件：{path}")
    try:
        with Image.open(path) as raw_img:
            raw_img.load()
            if raw_img.mode in ("RGBA", "LA") or (
                raw_img.mode == "P" and "transparency" in raw_img.info
            ):
                rgba = raw_img.convert("RGBA")
                backdrop = Image.new("RGBA", rgba.size, (*_CELL_BG, 255))
                composited = Image.alpha_composite(backdrop, rgba)
                return composited.convert("RGB")
            return raw_img.convert("RGB")
    except OSError as exc:
        raise ValueError(f"无法作为有效图像读取：{path}（{exc}）") from exc


def _compute_cell_size(images: Sequence[Image.Image]) -> tuple[int, int]:
    """根据四张输入图尺寸确定性计算统一单格宽高（保持合理上下界）。"""
    raw_w = max(img.width for img in images)
    raw_h = max(img.height for img in images)
    longest = max(raw_w, raw_h)
    if longest > _MAX_CELL_SIDE:
        scale = _MAX_CELL_SIDE / float(longest)
        cell_w = max(1, int(round(raw_w * scale)))
        cell_h = max(1, int(round(raw_h * scale)))
    else:
        cell_w = raw_w
        cell_h = raw_h
    return max(cell_w, _MIN_CELL_SIDE), max(cell_h, _MIN_CELL_SIDE)


def _render_quad_image(ordered_panels: Sequence[tuple[str, Image.Image]]) -> Image.Image:
    """将按面板编号 1..4 排列的 4 张图拼成带清晰匿名编号标注的 2x2 四宫格。"""
    cell_w, cell_h = _compute_cell_size([img for _, img in ordered_panels])
    tile_w = cell_w
    tile_h = _HEADER_HEIGHT + cell_h

    canvas_w = _OUTER_PAD * 2 + tile_w * 2 + _GRID_GAP
    canvas_h = _OUTER_PAD * 2 + tile_h * 2 + _GRID_GAP
    canvas = Image.new("RGB", (canvas_w, canvas_h), _CANVAS_BG)
    draw = ImageDraw.Draw(canvas)
    font = ImageFont.load_default(size=24)

    for idx, (panel_no, src_img) in enumerate(ordered_panels):
        row = idx // 2
        col = idx % 2
        x0 = _OUTER_PAD + col * (tile_w + _GRID_GAP)
        y0 = _OUTER_PAD + row * (tile_h + _GRID_GAP)

        # 绘制面板顶部匿名编号条（绝不遮挡画面，亦不泄露任何条件名）
        draw.rectangle(
            [x0, y0, x0 + tile_w - 1, y0 + _HEADER_HEIGHT - 1],
            fill=_HEADER_BG,
        )
        badge_w = 42
        badge_h = 28
        bx0 = x0 + (tile_w - badge_w) // 2
        by0 = y0 + (_HEADER_HEIGHT - badge_h) // 2
        draw.rounded_rectangle(
            [bx0, by0, bx0 + badge_w - 1, by0 + badge_h - 1],
            radius=6,
            fill=_BADGE_BG,
        )
        bbox = draw.textbbox((0, 0), panel_no, font=font)
        text_w = bbox[2] - bbox[0]
        text_h = bbox[3] - bbox[1]
        tx = bx0 + (badge_w - text_w) // 2 - bbox[0]
        ty = by0 + (badge_h - text_h) // 2 - bbox[1]
        draw.text((tx, ty), panel_no, fill=_BADGE_FG, font=font)

        # 绘制图像区域并保持原始宽高比居中缩放
        img_y0 = y0 + _HEADER_HEIGHT
        draw.rectangle(
            [x0, img_y0, x0 + cell_w - 1, img_y0 + cell_h - 1],
            fill=_CELL_BG,
        )
        fitted = ImageOps.contain(src_img, (cell_w, cell_h), method=Image.Resampling.LANCZOS)
        paste_x = x0 + (cell_w - fitted.width) // 2
        paste_y = img_y0 + (cell_h - fitted.height) // 2
        canvas.paste(fitted, (paste_x, paste_y))

        # 绘制整格细边框
        draw.rectangle(
            [x0, y0, x0 + tile_w - 1, y0 + tile_h - 1],
            outline=_BORDER_COLOR,
            width=1,
        )

    return canvas


def make_blind_pack(
    images: Mapping[str, Path | str],
    *,
    seed: int,
    out_dir: Path | str,
) -> dict[str, Path]:
    """将 4 个条件的图像按确定性随机种子打乱并拼成 2x2 匿名四宫格 PNG 与独立密钥 JSON。"""
    clean_seed = _validate_int_seed(seed)
    if not isinstance(images, Mapping):
        raise ValueError("images 必须为条件名到图像路径的映射字典。")
    if len(images) != EXPECTED_PANEL_COUNT:
        raise ValueError(
            f"盲评拼图需要严格传入 {EXPECTED_PANEL_COUNT} 个条件的图像，当前收到 {len(images)} 个。"
        )

    clean_images: dict[str, Path] = {}
    for raw_cond, raw_path in images.items():
        cond = _validate_non_empty_name(raw_cond, field_name="condition")
        if cond in clean_images:
            raise ValueError(f"存在重复的条件名：{cond!r}")
        clean_images[cond] = Path(raw_path)

    # 先按条件名确定性排序，再使用独立 Random(seed) 打乱，屏蔽字典插入顺序差异
    sorted_conditions = sorted(clean_images.keys())
    loaded_by_condition: dict[str, Image.Image] = {
        cond: _load_rgb_image(clean_images[cond]) for cond in sorted_conditions
    }

    shuffled_conditions = list(sorted_conditions)
    rng = random.Random(clean_seed)
    rng.shuffle(shuffled_conditions)

    panel_to_condition: dict[str, str] = {
        str(panel_idx): cond for panel_idx, cond in enumerate(shuffled_conditions, start=1)
    }
    condition_to_panel: dict[str, str] = {
        cond: panel_no
        for panel_no, cond in sorted(panel_to_condition.items(), key=lambda item: item[1])
    }

    ordered_panels = [
        (str(panel_idx), loaded_by_condition[panel_to_condition[str(panel_idx)]])
        for panel_idx in range(1, EXPECTED_PANEL_COUNT + 1)
    ]
    quad_img = _render_quad_image(ordered_panels)

    target_dir = Path(out_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    quad_path = target_dir / "quad.png"
    key_path = target_dir / "blind_key.json"

    # 不写入任何 PngInfo 文本块，防止泄露条件名、文件名或时间戳
    quad_img.save(quad_path, format="PNG")

    key_payload: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "seed": clean_seed,
        "panel_to_condition": panel_to_condition,
        "condition_to_panel": condition_to_panel,
    }
    _write_utf8_lf_json(key_path, key_payload)

    return {"quad": quad_path, "key": key_path}


def compute_kendall_w(rankings: Sequence[Sequence[int]]) -> float:
    """计算 m 位评审对 n 个对象严格排名的 Kendall 和谐系数 W。

    公式：``W = 12 * S / (m^2 * (n^3 - n))``，
    其中 ``S = sum_j (R_j - mean_R)^2``，``R_j`` 为第 j 个对象的秩和。
    """
    m = len(rankings)
    if m == 0:
        raise ValueError("评审人数 m 不能为 0。")

    n = len(rankings[0])
    if n < 2:
        raise ValueError(f"排序对象数量 n 必须至少为 2，收到：{n}")

    expected_ranks = list(range(1, n + 1))
    for idx, row in enumerate(rankings):
        if len(row) != n or sorted(row) != expected_ranks:
            raise ValueError(
                f"第 {idx + 1} 位评审的排名必须为 1 到 {n} 的不重复全排列，收到：{list(row)!r}"
            )

    # 令 2*(R_j - mean_R) = 2*R_j - m*(n + 1)，全程以精确整数计算分子分母避免浮点误差
    rank_sums = [sum(row[j] for row in rankings) for j in range(n)]
    twice_mean_sum = m * (n + 1)
    four_s = sum((2 * r_sum - twice_mean_sum) ** 2 for r_sum in rank_sums)
    denom = m * m * (n**3 - n)
    return (3 * four_s) / denom


def _load_panel_mapping(key_path: Path) -> dict[str, str]:
    """读取并校验盲评密钥 JSON 中的 `panel_to_condition` 一一映射。"""
    if not key_path.is_file():
        raise FileNotFoundError(f"未找到盲评密钥文件：{key_path}")
    payload = json.loads(key_path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or not isinstance(payload.get("panel_to_condition"), dict):
        raise ValueError(f"盲评密钥文件缺少合法的 panel_to_condition 映射：{key_path}")

    raw_map = payload["panel_to_condition"]
    if len(raw_map) < 2:
        raise ValueError(f"盲评密钥中的面板数量必须至少为 2，收到：{len(raw_map)}")

    panel_to_condition: dict[str, str] = {}
    seen_conditions: set[str] = set()
    for raw_panel, raw_cond in raw_map.items():
        panel_no = _validate_non_empty_name(str(raw_panel), field_name="panel_no")
        cond = _validate_non_empty_name(str(raw_cond), field_name="condition")
        if panel_no in panel_to_condition:
            raise ValueError(f"盲评密钥存在重复面板编号：{panel_no!r}")
        if cond in seen_conditions:
            raise ValueError(f"盲评密钥存在重复条件名：{cond!r}")
        panel_to_condition[panel_no] = cond
        seen_conditions.add(cond)
    return panel_to_condition


def _parse_strict_rank(raw_value: str, *, max_rank: int, context: str) -> int:
    """将 CSV 中的 rank 字段严格解析为 `1..max_rank` 的整数。"""
    cleaned = raw_value.strip()
    if not cleaned:
        raise ValueError(f"{context}：rank 不能为空。")
    try:
        rank = int(cleaned)
    except ValueError as exc:
        raise ValueError(f"{context}：rank 必须为整数，收到：{raw_value!r}") from exc
    if rank < 1 or rank > max_rank:
        raise ValueError(f"{context}：rank 必须在 1 到 {max_rank} 之间，收到：{rank}")
    return rank


def aggregate_ratings(
    csv_paths: Sequence[Path | str],
    key_path: Path | str,
) -> dict[str, Any]:
    """读取盲评密钥与评审 CSV 列表，还原原始条件名并计算平均排名与 Kendall 和谐系数 W。"""
    panel_to_condition = _load_panel_mapping(Path(key_path))
    expected_panels = set(panel_to_condition.keys())
    n_objects = len(panel_to_condition)

    if isinstance(csv_paths, (str, bytes, Path)):
        raise ValueError("csv_paths 必须为评审 CSV 路径列表。")
    path_list = [Path(p) for p in csv_paths]
    if not path_list:
        raise ValueError("至少需要 1 份评审 CSV 文件，当前评审人数为 0。")

    ratings_by_rater: dict[str, dict[str, int]] = {}
    rater_origin: dict[str, Path] = {}

    for csv_path in path_list:
        if not csv_path.is_file():
            raise FileNotFoundError(f"未找到评审 CSV 文件：{csv_path}")
        raw_text = csv_path.read_text(encoding="utf-8-sig")
        filtered_lines = [
            line
            for line in raw_text.splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
        if not filtered_lines:
            raise ValueError(f"评审 CSV 文件为空：{csv_path}")

        reader = csv.DictReader(io.StringIO("\n".join(filtered_lines)))
        if reader.fieldnames is None:
            raise ValueError(f"评审 CSV 缺少表头：{csv_path}")
        normalized_fields = [name.strip() for name in reader.fieldnames]
        reader.fieldnames = normalized_fields
        missing_cols = [col for col in RATING_CSV_COLUMNS if col not in normalized_fields]
        if missing_cols:
            raise ValueError(
                f"评审 CSV 缺少必填列 {missing_cols}（需要 {list(RATING_CSV_COLUMNS)}）：{csv_path}"
            )

        file_row_count = 0
        for row_idx, row in enumerate(reader, start=2):
            if row is None:
                continue
            ctx = f"{csv_path.name} 第 {row_idx} 行"
            if None in row:
                raise ValueError(f"{ctx}：存在超出表头列数的多余字段。")
            if all((str(val or "")).strip() == "" for val in row.values()):
                continue
            file_row_count += 1
            rater_id = _validate_non_empty_name(row.get("rater_id") or "", field_name=f"{ctx} rater_id")
            panel_no = _validate_non_empty_name(row.get("panel_no") or "", field_name=f"{ctx} panel_no")
            if panel_no not in expected_panels:
                raise ValueError(
                    f"{ctx}：未知的 panel_no={panel_no!r}，合法面板集合为 {sorted(expected_panels)}"
                )
            rank = _parse_strict_rank(row.get("rank") or "", max_rank=n_objects, context=ctx)

            prev_origin = rater_origin.get(rater_id)
            if prev_origin is not None and prev_origin != csv_path:
                raise ValueError(
                    f"评审编号 {rater_id!r} 同时出现在多份 CSV 文件中（{prev_origin.name} 与 {csv_path.name}）。"
                )
            rater_origin[rater_id] = csv_path
            rater_map = ratings_by_rater.setdefault(rater_id, {})
            if panel_no in rater_map:
                raise ValueError(f"{ctx}：评审 {rater_id!r} 对面板 {panel_no!r} 重复提交排名。")
            rater_map[panel_no] = rank

        if file_row_count == 0:
            raise ValueError(f"评审 CSV 文件不包含任何评分数据行：{csv_path}")

    n_raters = len(ratings_by_rater)
    if n_raters == 0:
        raise ValueError("有效评审人数为 0，无法汇总。")

    expected_rank_perm = list(range(1, n_objects + 1))
    for rater_id, rater_map in ratings_by_rater.items():
        if set(rater_map.keys()) != expected_panels:
            missing_panels = sorted(expected_panels - set(rater_map.keys()))
            raise ValueError(f"评审 {rater_id!r} 未完成全部面板评分，缺少面板：{missing_panels}")
        if sorted(rater_map.values()) != expected_rank_perm:
            raise ValueError(
                f"评审 {rater_id!r} 的排名必须为 1 到 {n_objects} 的不重复全排列，收到：{rater_map}"
            )

    sorted_conditions = sorted(panel_to_condition.values())
    condition_to_panel = {cond: panel_no for panel_no, cond in panel_to_condition.items()}

    # 还原到原始条件名顺序后构造矩阵与平均排名
    ordered_rater_ids = sorted(ratings_by_rater.keys())
    rankings_matrix: list[list[int]] = [
        [ratings_by_rater[rid][condition_to_panel[cond]] for cond in sorted_conditions]
        for rid in ordered_rater_ids
    ]

    mean_rank: dict[str, float] = {
        cond: sum(row[idx] for row in rankings_matrix) / n_raters
        for idx, cond in enumerate(sorted_conditions)
    }
    kendall_w = compute_kendall_w(rankings_matrix)

    result: dict[str, Any] = {
        "n_raters": n_raters,
        "mean_rank": mean_rank,
        "kendall_w": kendall_w,
    }
    if n_raters < MIN_RECOMMENDED_RATERS:
        result["warning"] = LOW_RATER_WARNING
    return result


def _parse_image_assignments(entries: Sequence[str]) -> dict[str, Path]:
    """解析命令行 `--image CONDITION=PATH` 参数列表为条件映射字典。"""
    parsed: dict[str, Path] = {}
    for entry in entries:
        if "=" not in entry:
            raise ValueError(f"--image 参数格式必须为 CONDITION=PATH，收到：{entry!r}")
        cond_raw, path_raw = entry.split("=", 1)
        cond = _validate_non_empty_name(cond_raw, field_name="condition")
        path_str = _validate_non_empty_name(path_raw, field_name="image_path")
        if cond in parsed:
            raise ValueError(f"--image 参数中存在重复的条件名：{cond!r}")
        parsed[cond] = Path(path_str)
    return parsed


def build_parser() -> argparse.ArgumentParser:
    """构建 `python -m gah_evals.human.blind_eval` 命令行参数解析器。"""
    parser = argparse.ArgumentParser(
        prog="python -m gah_evals.human.blind_eval",
        description="多人匿名盲评 2x2 拼图生成（pack）与评审汇总/Kendall W 计算（aggregate）工具。",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    pack_parser = subparsers.add_parser(
        "pack",
        help="将 4 个条件的截图按 seed 打乱拼成 2x2 匿名四宫格 quad.png 并保存 blind_key.json。",
    )
    pack_parser.add_argument(
        "--image",
        action="append",
        required=True,
        metavar="CONDITION=PATH",
        help="条件名与图像路径对（需重复传入 4 次，例如 a_text=a.png）。",
    )
    pack_parser.add_argument(
        "--seed",
        required=True,
        type=int,
        help="确定性随机打乱种子。",
    )
    pack_parser.add_argument(
        "--out-dir",
        required=True,
        type=Path,
        help="输出目录（保存 quad.png 与 blind_key.json）。",
    )

    agg_parser = subparsers.add_parser(
        "aggregate",
        help="读取盲评密钥与多份评审 CSV，输出各条件平均排名与 Kendall 和谐系数 W。",
    )
    agg_parser.add_argument(
        "--key",
        required=True,
        type=Path,
        help="blind_key.json 密钥文件路径。",
    )
    agg_parser.add_argument(
        "--ratings",
        nargs="+",
        required=True,
        type=Path,
        help="一份或多份真人评审 CSV 路径（表头：rater_id,panel_no,rank）。",
    )
    agg_parser.add_argument(
        "--out",
        default=None,
        type=Path,
        help="可选：将汇总结果同步写入的 JSON 文件路径。",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """命令行主入口：分发执行 `pack` 或 `aggregate` 子命令。"""
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        if args.command == "pack":
            images = _parse_image_assignments(args.image)
            paths = make_blind_pack(images, seed=args.seed, out_dir=args.out_dir)
            payload = {
                "ok": True,
                "quad": str(paths["quad"]),
                "key": str(paths["key"]),
            }
            print(json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False))
            return 0

        if args.command == "aggregate":
            result = aggregate_ratings(args.ratings, args.key)
            if args.out is not None:
                _write_utf8_lf_json(args.out, result)
            print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
            return 0

        parser.error(f"未知子命令：{args.command}")
    except (ValueError, FileNotFoundError, OSError, json.JSONDecodeError) as exc:
        print(f"盲评工具执行失败：{exc}", file=sys.stderr)
        return 1

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
