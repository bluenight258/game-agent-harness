"""人工手动搭建白模的实测计时记录与追加统计模块（`gah_evals.human.timing`）。

核心职责：
1. `record_timing`：严格校验引擎标识（`ue` / `godot`）、场景名、测试者匿名编号及有限正数秒数，
   以追加方式写入 JSON 记录文件（绝不覆盖已有记录），并自动重算全量与按 `(engine, scene)`
   分组的 `count`、`mean_seconds`、`sd_seconds`（样本标准差，单条记录时为 `None`）。
2. 真人工数据零伪造：不提供任何默认秒数、不提供任何估算模式，拒绝一切非正数、NaN 或无穷大值。
3. 支持 `python -m gah_evals.human.timing` 命令行直接调用。
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import statistics
import sys
from typing import Any

__all__ = [
    "SCHEMA_VERSION",
    "VALID_ENGINES",
    "build_parser",
    "main",
    "record_timing",
    "summarize_seconds",
    "validate_engine",
    "validate_non_empty_text",
    "validate_seconds",
]

SCHEMA_VERSION: int = 1
VALID_ENGINES: tuple[str, ...] = ("ue", "godot")


def _clean_float(value: float, *, decimals: int = 6) -> float:
    """将有限浮点规整为最多指定小数位并消除 -0.0。"""
    if not math.isfinite(value):
        raise ValueError(f"统计数值必须为有限实数，收到：{value!r}")
    rounded = round(float(value), decimals)
    return 0.0 if rounded == 0.0 else rounded


def _write_utf8_lf_json(path: Path, payload: dict[str, Any]) -> Path:
    """以 UTF-8 无 BOM、纯 LF 换行写出严格不允许 NaN/Inf 的 JSON 文件。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    rendered = json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    normalized = rendered.replace("\r\n", "\n").replace("\r", "\n")
    target.write_bytes(normalized.encode("utf-8"))
    return target


def validate_engine(engine: str) -> str:
    """校验目标引擎标识（仅允许 `ue` 或 `godot`）。"""
    if not isinstance(engine, str):
        raise ValueError(f"engine 必须为字符串，收到：{type(engine).__name__}")
    if engine not in VALID_ENGINES:
        raise ValueError(f"非法 engine 取值：{engine!r}，仅允许 {list(VALID_ENGINES)}")
    return engine


def validate_non_empty_text(value: str, *, field_name: str) -> str:
    """校验非空文本字段（去除首尾空白，禁止控制字符）。"""
    if not isinstance(value, str):
        raise ValueError(f"{field_name} 必须为字符串，收到：{type(value).__name__}")
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{field_name} 不能为空。")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise ValueError(f"{field_name} 不能包含控制字符：{value!r}")
    return cleaned


def validate_seconds(seconds: float | int) -> float:
    """校验人工实测秒数必须为有限正数（严格大于 0，排除 bool/NaN/Inf）。"""
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)):
        raise ValueError(f"seconds 必须为有限正数，收到：{seconds!r}")
    val = float(seconds)
    if not math.isfinite(val) or val <= 0.0:
        raise ValueError(f"seconds 必须为大于 0 的有限实数，收到：{seconds!r}")
    return val


def summarize_seconds(values: Sequence[float]) -> dict[str, Any]:
    """计算计时秒数序列的样本数、均值与样本标准差（`count <= 1` 时 `sd_seconds` 为 `None`）。"""
    cleaned = [validate_seconds(v) for v in values]
    count = len(cleaned)
    if count == 0:
        return {
            "count": 0,
            "mean_seconds": None,
            "sd_seconds": None,
        }
    mean_val = _clean_float(statistics.fmean(cleaned))
    sd_val: float | None = _clean_float(statistics.stdev(cleaned)) if count >= 2 else None
    return {
        "count": count,
        "mean_seconds": mean_val,
        "sd_seconds": sd_val,
    }


def _extract_record_seconds(record: dict[str, Any]) -> float:
    """从已有记录条目中读取并校验实测秒数字段。"""
    if "seconds" in record:
        return validate_seconds(record["seconds"])
    if "elapsed_seconds" in record:
        return validate_seconds(record["elapsed_seconds"])
    raise ValueError("已有计时记录缺少 seconds 字段。")


def _load_existing_records(out_path: Path) -> list[dict[str, Any]]:
    """若目标文件已存在，读取并校验其既有记录列表，防止误覆盖损坏数据。"""
    if not out_path.exists():
        return []
    if not out_path.is_file():
        raise ValueError(f"输出路径不是普通文件：{out_path}")
    raw_text = out_path.read_text(encoding="utf-8")
    payload = json.loads(raw_text)
    if not isinstance(payload, dict) or not isinstance(payload.get("records"), list):
        raise ValueError(f"已有计时文件结构无效（缺少 records 列表）：{out_path}")
    records: list[dict[str, Any]] = []
    for idx, item in enumerate(payload["records"]):
        if not isinstance(item, dict):
            raise ValueError(f"已有计时文件第 {idx} 条记录不是对象：{out_path}")
        _extract_record_seconds(item)
        records.append(dict(item))
    return records


def record_timing(
    *,
    engine: str,
    scene: str,
    participant: str,
    seconds: float | int,
    out_path: Path | str,
    notes: str = "",
) -> dict[str, Any]:
    """校验并追加一条真人搭建白模计时记录至 JSON 文件，返回包含汇总统计的完整数据。"""
    clean_engine = validate_engine(engine)
    clean_scene = validate_non_empty_text(scene, field_name="scene")
    clean_participant = validate_non_empty_text(participant, field_name="participant")
    clean_seconds = validate_seconds(seconds)
    if not isinstance(notes, str):
        raise ValueError(f"notes 必须为字符串，收到：{type(notes).__name__}")
    clean_notes = notes.strip()

    target = Path(out_path)
    records = _load_existing_records(target)

    new_record: dict[str, Any] = {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "engine": clean_engine,
        "scene": clean_scene,
        "participant": clean_participant,
        "seconds": clean_seconds,
        "notes": clean_notes,
    }
    records.append(new_record)

    all_seconds = [_extract_record_seconds(rec) for rec in records]
    overall_summary = summarize_seconds(all_seconds)

    grouped_values: dict[str, list[float]] = {}
    for rec in records:
        rec_engine = str(rec.get("engine", "unknown"))
        rec_scene = str(rec.get("scene", "unknown"))
        group_key = f"{rec_engine}__{rec_scene}"
        grouped_values.setdefault(group_key, []).append(_extract_record_seconds(rec))

    summary_by_group = {
        key: summarize_seconds(vals) for key, vals in sorted(grouped_values.items())
    }

    payload: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "records": records,
        "summary": overall_summary,
        "summary_by_engine_and_scene": summary_by_group,
    }
    _write_utf8_lf_json(target, payload)
    return payload


def build_parser() -> argparse.ArgumentParser:
    """构建 `python -m gah_evals.human.timing` 命令行参数解析器（无任何默认秒数）。"""
    parser = argparse.ArgumentParser(
        prog="python -m gah_evals.human.timing",
        description="追加记录人类在 UE 或 Godot 中手工搭建白模的实测耗时（不提供默认秒数或估算模式）。",
    )
    parser.add_argument(
        "--engine",
        required=True,
        choices=VALID_ENGINES,
        help="所用引擎：仅允许 ue 或 godot。",
    )
    parser.add_argument(
        "--scene",
        required=True,
        type=str,
        help="场景标识（例如 cyber_vault 或 tingyu_courtyard）。",
    )
    parser.add_argument(
        "--participant",
        required=True,
        type=str,
        help="受试者匿名编号（非空，例如 P01）。",
    )
    parser.add_argument(
        "--seconds",
        required=True,
        type=float,
        help="真实秒表测得的耗时（秒），必须为大于 0 的有限实数。",
    )
    parser.add_argument(
        "--out",
        required=True,
        type=Path,
        help="计时记录 JSON 输出路径（文件已存在时追加记录，不覆盖）。",
    )
    parser.add_argument(
        "--notes",
        default="",
        type=str,
        help="可选备注说明（例如熟练度或环境说明）。",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """命令行主入口：校验并追加单条人工计时记录，打印汇总统计 JSON。"""
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        payload = record_timing(
            engine=args.engine,
            scene=args.scene,
            participant=args.participant,
            seconds=args.seconds,
            out_path=args.out,
            notes=args.notes,
        )
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        print(f"记录人工计时失败：{exc}", file=sys.stderr)
        return 1

    summary = payload["summary"]
    output = {
        "ok": True,
        "out": str(Path(args.out)),
        "recorded": payload["records"][-1],
        "count": summary["count"],
        "mean_seconds": summary["mean_seconds"],
        "sd_seconds": summary["sd_seconds"],
        "summary": summary,
        "summary_by_engine_and_scene": payload["summary_by_engine_and_scene"],
    }
    print(json.dumps(output, ensure_ascii=False, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
