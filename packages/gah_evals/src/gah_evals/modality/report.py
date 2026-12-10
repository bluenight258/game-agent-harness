"""跨引擎四种输入模态评估的一条命令裁判与确定性报告生成模块。

核心职责：
1. `judge_run`：读取单场运行目录的 `run_meta.json`（或兼容历史 Godot 样例目录结构）与最终场景产出
   （Godot `.tscn` 或 UE Actor 导出 JSON），调用统一指标函数计算布局还原保真度、真值偏离率与三级结构锁审计；
   严格遵循 `refine_protocol_v1` 协议：
   - `c_primitives` / `d_engine_sync` 几何还原类指标附 `"guaranteed_by_input": True`；
   - `a_text` / `b_sketch_png` 无锁定基线，`locked_mutation_rate_pct` 与 `protected_preserved_rate_pct` 严格为 `None`；
   - 审计不干净（`audit.clean == False`）与超时/未完成运行完整保留并显式标注，绝不删除。
2. `build_report`：按 `(engine, scene_id, condition, model)` 确定性分组聚合（`n`、`mean`、样本标准差 `sd`
   在 `n <= 1` 时严格为 `None`、`min`、`max`），输出严格确定性（无当前时间戳与随机值、逐字节可复现）的
   简体中文 Markdown 与结构化 JSON 报告；人工搭白模耗时与多人盲评排名栏固定保留为 `待真人数据`。
3. `judge_runs_root` / `load_judged_runs` / `write_judged_json` / `write_report_files`：支撑
   `python -m gah_evals.modality judge` 与 `report` 两条端到端命令行。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import json
import math
from pathlib import Path
import re
import statistics
from typing import Any

from .godot_io import observed_from_godot_tscn
from .metrics import (
    ObservedElement,
    compute_gt_deviation,
    compute_layout_fidelity,
    compute_lock_audit,
)
from .scene_spec import SceneSpec, _normalize_json_value, _round_float6, load_scene_spec

__all__ = [
    "GEOMETRY_METRIC_KEYS",
    "HUMAN_DATA_PLACEHOLDER",
    "LEGACY_GODOT_PROVENANCE_NOTE",
    "LOCK_METRIC_KEYS",
    "OPERATIONAL_METRIC_KEYS",
    "build_report",
    "judge_run",
    "judge_runs_root",
    "load_judged_runs",
    "write_judged_json",
    "write_report_files",
]

LEGACY_GODOT_PROVENANCE_NOTE: str = "来自 v0.5.1 旧运行，按新口径重判"
HUMAN_DATA_PLACEHOLDER: str = "待真人数据"

GEOMETRY_METRIC_KEYS: tuple[str, ...] = (
    "position_rmse_m",
    "xz_rmse_m",
    "mean_footprint_iou",
    "room_size_error_pct",
    "gt_deviation_rate_pct",
)
LOCK_METRIC_KEYS: tuple[str, ...] = (
    "locked_mutation_rate_pct",
    "protected_preserved_rate_pct",
)
OPERATIONAL_METRIC_KEYS: tuple[str, ...] = (
    "duration_s",
    "effective_tokens",
    "total_tokens",
    "llm_turns",
    "checklist_passed",
    "checklist_score",
)

_VALID_ENGINES: frozenset[str] = frozenset({"ue", "godot"})
_CONDITION_ALIASES: dict[str, str] = {
    "a": "a_text",
    "a_text": "a_text",
    "cond_a_text": "a_text",
    "b": "b_sketch_png",
    "b_sketch_png": "b_sketch_png",
    "cond_b_sketch_png": "b_sketch_png",
    "c": "c_primitives",
    "c_primitives": "c_primitives",
    "cond_c_primitives": "c_primitives",
    "d": "d_engine_sync",
    "d_engine_sync": "d_engine_sync",
    "cond_d_engine_sync": "d_engine_sync",
}
_CONDITION_SHORT_CODE: dict[str, str] = {
    "a_text": "a",
    "b_sketch_png": "b",
    "c_primitives": "c",
    "d_engine_sync": "d",
}
_CONDITION_LABELS_ZH: dict[str, str] = {
    "a_text": "纯文字描述",
    "b_sketch_png": "规范草图 PNG",
    "c_primitives": "结构图元 JSON",
    "d_engine_sync": "引擎原生锁定白模同步",
}
_CONDITION_DIR_NAMES: frozenset[str] = frozenset(
    {
        "cond_a_text",
        "cond_b_sketch_png",
        "cond_c_primitives",
        "cond_d_engine_sync",
        "a_text",
        "b_sketch_png",
        "c_primitives",
        "d_engine_sync",
    }
)
_SCENE_ALIASES: dict[str, str] = {
    "chinese_courtyard": "tingyu_courtyard",
    "courtyard": "tingyu_courtyard",
    "tingyu_courtyard": "tingyu_courtyard",
    "vault": "cyber_vault",
    "cyber_vault": "cyber_vault",
}
_COMPLETED_STATUSES: frozenset[str] = frozenset({"completed", "ok", "success", "done", "passed"})
_INCOMPLETE_STATUSES: frozenset[str] = frozenset(
    {"timeout", "incomplete", "failed", "error", "aborted", "cancelled"}
)
_METRIC_DECIMALS: dict[str, int] = {
    "position_rmse_m": 4,
    "xz_rmse_m": 4,
    "mean_footprint_iou": 4,
    "room_size_error_pct": 2,
    "gt_deviation_rate_pct": 2,
    "locked_mutation_rate_pct": 2,
    "protected_preserved_rate_pct": 2,
    "duration_s": 2,
    "effective_tokens": 1,
    "total_tokens": 1,
    "llm_turns": 2,
    "checklist_passed": 2,
    "checklist_score": 2,
}
_DEFAULT_SCENES_DIR: Path = Path(__file__).resolve().parents[3] / "scenes"
_REPEAT_RE = re.compile(r"(?:^|_)r(\d+)(?:$|_)")


def load_refine_protocol() -> dict[str, Any]:
    """按需调用 `gah_core.protocol.load_refine_protocol`，兼容测试桩动态替换。"""
    import gah_core.protocol as gah_protocol

    return gah_protocol.load_refine_protocol()


def _round_clean(value: float | int, decimals: int) -> float:
    """将有限实数四舍五入至指定小数位并消除 -0.0。"""
    val = float(value)
    if not math.isfinite(val):
        raise ValueError(f"指标数值必须为有限实数，收到：{value!r}")
    rounded = round(val, decimals)
    return 0.0 if rounded == 0.0 else rounded


def _to_optional_float(value: Any, *, decimals: int | None = None) -> float | None:
    """将可选数值字段转换为有限浮点（None 或布尔值按缺省处理）。"""
    if value is None or isinstance(value, bool):
        return None
    val = float(value)
    if not math.isfinite(val):
        return None
    if decimals is not None:
        return _round_clean(val, decimals)
    return _round_float6(val)


def _to_optional_int(value: Any) -> int | None:
    """将可选整型字段转换为整数（None 或布尔值返回 None）。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    val = float(value)
    if not math.isfinite(val):
        return None
    return int(round(val))


def _write_utf8_lf(path: Path, text: str) -> Path:
    """以 UTF-8 无 BOM、纯 LF 换行写出文本文件。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    target.write_bytes(normalized.encode("utf-8"))
    return target


def _normalize_engine(engine: str) -> str:
    """校验并规整引擎标识（仅允许 `ue` 或 `godot`）。"""
    cleaned = str(engine or "").strip().lower()
    if cleaned not in _VALID_ENGINES:
        raise ValueError(f"非法引擎取值：{engine!r}，允许值为 {sorted(_VALID_ENGINES)}")
    return cleaned


def _normalize_condition(raw: str | None) -> str:
    """将条件名称或历史目录别名规整为标准四路条件标识。"""
    if raw is None:
        return ""
    cleaned = str(raw).strip().lower()
    if cleaned in _CONDITION_ALIASES:
        return _CONDITION_ALIASES[cleaned]
    for alias, canonical in _CONDITION_ALIASES.items():
        if len(alias) > 1 and alias in cleaned:
            return canonical
    return cleaned


def _normalize_scene_id(raw: str | None) -> str:
    """将场景标识或历史目录名称规整为标准 `scene_id`。"""
    if raw is None:
        return ""
    cleaned = str(raw).strip().lower()
    return _SCENE_ALIASES.get(cleaned, cleaned)


def _normalize_status(raw: Any) -> str:
    """规整运行完成状态字符串，保持 `timeout` / `incomplete` / `failed` 等原样语义。"""
    if raw is None:
        return "completed"
    cleaned = str(raw).strip().lower()
    if not cleaned or cleaned in _COMPLETED_STATUSES:
        return "completed"
    return cleaned


def _is_metric_guaranteed(
    metric_id: str,
    condition: str,
    protocol: Mapping[str, Any],
) -> bool:
    """依据共享精修协议判定某条件下的某指标是否属于“由输入保证”。"""
    geom_metrics = protocol.get("geometry_metrics") or {}
    metric_cfg = geom_metrics.get(metric_id)
    if not isinstance(metric_cfg, Mapping):
        return False
    rule = metric_cfg.get("guaranteed_by_input_rule")
    if not isinstance(rule, Mapping):
        return False
    cond_list = [str(c).strip().lower() for c in (rule.get("conditions") or [])]
    short_code = _CONDITION_SHORT_CODE.get(condition, condition)
    return bool(rule.get("value", True)) and (
        condition in cond_list or short_code in cond_list
    )


def _is_lock_audit_applicable(condition: str, protocol: Mapping[str, Any]) -> bool:
    """依据共享精修协议判定某条件是否具备锁定基线并适用锁定审计指标。"""
    geom_metrics = protocol.get("geometry_metrics") or {}
    metric_cfg = geom_metrics.get("locked_mutation_rate_pct")
    if not isinstance(metric_cfg, Mapping):
        return condition in {"c_primitives", "d_engine_sync"}
    applicable = [str(c).strip().lower() for c in (metric_cfg.get("applicable_conditions") or [])]
    short_code = _CONDITION_SHORT_CODE.get(condition, condition)
    return condition in applicable or short_code in applicable


def _guaranteed_label_zh(protocol: Mapping[str, Any]) -> str:
    """从共享精修协议读取“由输入保证”的中文标注文本。"""
    geom_metrics = protocol.get("geometry_metrics") or {}
    pos_cfg = geom_metrics.get("position_rmse_m")
    if isinstance(pos_cfg, Mapping):
        rule = pos_cfg.get("guaranteed_by_input_rule")
        if isinstance(rule, Mapping) and str(rule.get("label_zh") or "").strip():
            return str(rule["label_zh"]).strip()
    return "由输入保证"


def _infer_model_and_repeat(*names: str) -> tuple[str, int]:
    """从目录名或运行标识推断模型名称（`inherit` / `flash`）与重复轮次编号。"""
    combined = "_".join(n.strip().lower() for n in names if n and n.strip())
    model = "flash" if "flash" in combined else "inherit"
    repeat = 1
    for candidate in names:
        low = candidate.strip().lower()
        m = _REPEAT_RE.search(low)
        if m:
            repeat = int(m.group(1))
            break
    return model, repeat


def _infer_scene_id_from_dir(run_dir: Path) -> str:
    """从历史 Godot 样例目录名、父批次名或 `.tscn` 文件名推断标准 `scene_id`。"""
    parts_low = " ".join(p.lower() for p in (run_dir.name, run_dir.parent.name))
    if "vault" in parts_low or "modality_ablation" in parts_low:
        return "cyber_vault"
    if "courtyard" in parts_low or "tingyu" in parts_low:
        return "tingyu_courtyard"
    scenes_sub = run_dir / "scenes"
    search_root = scenes_sub if scenes_sub.is_dir() else run_dir
    for tscn_file in sorted(search_root.glob("*.tscn")):
        stem = tscn_file.stem.lower()
        if "vault" in stem:
            return "cyber_vault"
        if "courtyard" in stem or "tingyu" in stem:
            return "tingyu_courtyard"
    return ""


def _normalize_violations(raw_violations: Any) -> list[dict[str, Any]]:
    """将轨迹审计违规记录列表规整并按 `(line, substring)` 确定性排序。"""
    if not isinstance(raw_violations, Sequence) or isinstance(raw_violations, (str, bytes)):
        return []
    normalized: list[dict[str, Any]] = []
    for item in raw_violations:
        if isinstance(item, Mapping):
            line_val = _to_optional_int(item.get("line"))
            sub_val = str(item.get("substring") or item.get("reason") or item.get("message") or "").strip()
            entry: dict[str, Any] = {
                "line": line_val if line_val is not None else 0,
                "substring": sub_val,
            }
            normalized.append(entry)
        elif isinstance(item, str) and item.strip():
            normalized.append({"line": 0, "substring": item.strip()})
    normalized.sort(key=lambda x: (int(x["line"]), str(x["substring"])))
    return normalized


def _extract_audit(meta: Mapping[str, Any]) -> dict[str, Any]:
    """从运行元数据提取标准轨迹审计字典 `{"clean": bool | None, "violations": [...]}`。"""
    raw_audit = meta.get("audit")
    if isinstance(raw_audit, Mapping):
        raw_clean = raw_audit.get("clean")
        violations = _normalize_violations(raw_audit.get("violations"))
        if raw_clean is None:
            clean: bool | None = False if violations else None
        else:
            clean = bool(raw_clean)
        return {"clean": clean, "violations": violations}

    raw_tr = meta.get("transcript")
    if isinstance(raw_tr, Mapping) and "blind_audit_clean" in raw_tr:
        violations = _normalize_violations(raw_tr.get("violations"))
        clean_val = raw_tr.get("blind_audit_clean")
        return {
            "clean": bool(clean_val) if clean_val is not None else None,
            "violations": violations,
        }

    if "blind_audit_clean" in meta:
        violations = _normalize_violations(meta.get("violations"))
        clean_val = meta.get("blind_audit_clean")
        return {
            "clean": bool(clean_val) if clean_val is not None else None,
            "violations": violations,
        }

    return {"clean": None, "violations": []}


def _extract_tokens(meta: Mapping[str, Any]) -> dict[str, int | None]:
    """从运行元数据（支持平铺、tokens 子对象或 transcript 子对象）提取 Token 与轮次统计。"""
    sources: list[Mapping[str, Any]] = []
    if isinstance(meta.get("tokens"), Mapping):
        sources.append(meta["tokens"])
    if isinstance(meta.get("transcript"), Mapping):
        sources.append(meta["transcript"])
    sources.append(meta)

    def _pick_int(*keys: str) -> int | None:
        for src in sources:
            for key in keys:
                if key in src and src[key] is not None:
                    val = _to_optional_int(src[key])
                    if val is not None:
                        return val
        return None

    input_tok = _pick_int("input_tokens", "input_tokens_uncached")
    cache_tok = _pick_int("cache_read_tokens")
    output_tok = _pick_int("output_tokens")
    effective_tok = _pick_int("effective_tokens", "uncached_plus_output")
    total_tok = _pick_int("total_tokens", "gross_total_tokens")
    llm_turns = _pick_int("llm_turns", "turns")
    tool_calls = _pick_int("tool_calls_total", "tool_calls")

    if effective_tok is None and input_tok is not None and output_tok is not None:
        effective_tok = input_tok + output_tok
    if total_tok is None and input_tok is not None and output_tok is not None:
        total_tok = input_tok + (cache_tok or 0) + output_tok

    return {
        "input_tokens": input_tok,
        "cache_read_tokens": cache_tok,
        "output_tokens": output_tok,
        "effective_tokens": effective_tok,
        "total_tokens": total_tok,
        "llm_turns": llm_turns,
        "tool_calls_total": tool_calls,
    }


def _extract_checklist(meta: Mapping[str, Any]) -> dict[str, Any]:
    """从运行元数据提取统一 5 项精修清单通过项数、总项数、总分与失败项列表。"""
    raw_cl = meta.get("checklist")
    passed: int | None = None
    total: int | None = None
    score: float | None = None
    failed_items: list[str] = []

    if isinstance(raw_cl, Mapping):
        passed = _to_optional_int(raw_cl.get("passed", raw_cl.get("passed_count")))
        total = _to_optional_int(raw_cl.get("total", raw_cl.get("total_count")))
        score = _to_optional_float(raw_cl.get("score", raw_cl.get("total_score")), decimals=2)
        raw_failed = raw_cl.get("failed_items", raw_cl.get("failed"))
        if isinstance(raw_failed, Sequence) and not isinstance(raw_failed, (str, bytes)):
            failed_items = sorted({str(x).strip() for x in raw_failed if str(x).strip()})

        items = raw_cl.get("items")
        if isinstance(items, Mapping) and items:
            if total is None:
                total = len(items)
            if passed is None:
                passed = sum(
                    1
                    for item_v in items.values()
                    if isinstance(item_v, Mapping) and bool(item_v.get("passed"))
                )
            if score is None:
                item_scores = [
                    _to_optional_float(item_v.get("score"))
                    for item_v in items.values()
                    if isinstance(item_v, Mapping) and item_v.get("score") is not None
                ]
                valid_scores = [s for s in item_scores if s is not None]
                if valid_scores and len(valid_scores) == len(items):
                    score = _round_clean(sum(valid_scores), 2)
            if not failed_items:
                failed_items = sorted(
                    str(k)
                    for k, item_v in items.items()
                    if isinstance(item_v, Mapping) and not bool(item_v.get("passed"))
                )
    else:
        passed = _to_optional_int(meta.get("checklist_passed"))
        total = _to_optional_int(meta.get("checklist_total"))
        score = _to_optional_float(meta.get("checklist_score"), decimals=2)
        raw_failed = meta.get("checklist_failed")
        if isinstance(raw_failed, Sequence) and not isinstance(raw_failed, (str, bytes)):
            failed_items = sorted({str(x).strip() for x in raw_failed if str(x).strip()})

    return {
        "passed": passed,
        "total": total,
        "score": score,
        "failed_items": failed_items,
    }


def _extract_duration_s(meta: Mapping[str, Any]) -> float | None:
    """提取单场墙钟耗时（秒），兼容 `duration_s` 与 `wall_time_s` 及 `transcript.wall_time_s`。"""
    for key in ("duration_s", "wall_time_s"):
        if key in meta and meta[key] is not None:
            val = _to_optional_float(meta[key], decimals=2)
            if val is not None:
                return val
    raw_tr = meta.get("transcript")
    if isinstance(raw_tr, Mapping):
        for key in ("duration_s", "wall_time_s"):
            if key in raw_tr and raw_tr[key] is not None:
                val = _to_optional_float(raw_tr[key], decimals=2)
                if val is not None:
                    return val
    return None


def _resolve_optional_path(run_dir: Path, raw_path: Any) -> Path | None:
    """将元数据中声明的相对或绝对产出路径解析为 `Path`。"""
    if not isinstance(raw_path, str) or not raw_path.strip():
        return None
    cand = Path(raw_path.strip())
    if not cand.is_absolute():
        cand = run_dir / cand
    return cand


def _find_godot_tscn_path(
    run_dir: Path,
    meta: Mapping[str, Any],
    spec: SceneSpec,
) -> Path | None:
    """按优先级定位 Godot 运行目录下的最终场景 `.tscn` 文件。"""
    for key in ("scene_path", "tscn_path", "output_path", "artifact_path"):
        explicit = _resolve_optional_path(run_dir, meta.get(key))
        if explicit is not None and explicit.is_file():
            return explicit

    direct_candidates = [
        run_dir / "final.tscn",
        run_dir / "scenes" / f"{spec.scene_id}.tscn",
    ]
    if spec.scene_id == "tingyu_courtyard":
        direct_candidates.append(run_dir / "scenes" / "chinese_courtyard.tscn")
    for cand in direct_candidates:
        if cand.is_file():
            return cand

    for subdir in (run_dir / "scenes", run_dir / "outputs", run_dir):
        if subdir.is_dir():
            found = sorted(p for p in subdir.glob("*.tscn") if p.is_file())
            if found:
                return found[0]

    recursive = sorted(
        p
        for p in run_dir.rglob("*.tscn")
        if p.is_file()
        and not any(part.startswith(("_ref", ".")) for part in p.relative_to(run_dir).parts)
    )
    return recursive[0] if recursive else None


def _find_ue_dump_path(run_dir: Path, meta: Mapping[str, Any]) -> Path | None:
    """按优先级定位 UE 运行目录下的 Actor 观测导出 JSON 文件。"""
    for key in ("observed_path", "ue_dump_path", "scene_path", "output_path", "artifact_path"):
        explicit = _resolve_optional_path(run_dir, meta.get(key))
        if explicit is not None and explicit.is_file():
            return explicit

    candidate_names = ("observed.json", "ue_observation.json", "ue_dump.json")
    for base in (run_dir, run_dir / "outputs"):
        if not base.is_dir():
            continue
        for name in candidate_names:
            cand = base / name
            if cand.is_file():
                return cand
    return None


def _parse_origin_cm(raw: Any) -> tuple[float, float, float]:
    """将可选 `origin_cm` 解析为三维厘米浮点元组。"""
    if raw is None:
        return (0.0, 0.0, 0.0)
    if isinstance(raw, (str, bytes)) or not isinstance(raw, Sequence) or len(raw) != 3:
        raise ValueError(f"origin_cm 必须为包含 3 个数值的序列，收到：{raw!r}")
    return (float(raw[0]), float(raw[1]), float(raw[2]))


def _extract_observed_elements(
    run_dir: Path,
    *,
    engine: str,
    spec: SceneSpec,
    meta: Mapping[str, Any],
) -> tuple[list[ObservedElement] | None, Path | None]:
    """根据目标引擎定位并解析单场最终场景的 IR 观测元素列表。"""
    if engine == "godot":
        tscn_path = _find_godot_tscn_path(run_dir, meta, spec)
        if tscn_path is None:
            return None, None
        tscn_text = tscn_path.read_text(encoding="utf-8", errors="replace")
        return observed_from_godot_tscn(tscn_text), tscn_path

    from .ue_io import observed_from_ue_dump

    dump_path = _find_ue_dump_path(run_dir, meta)
    if dump_path is None:
        return None, None
    dump = json.loads(dump_path.read_text(encoding="utf-8"))
    if not isinstance(dump, Mapping):
        raise ValueError(f"UE 观测导出文件顶层必须为 JSON 对象：{dump_path}")

    raw_origin = meta.get("origin_cm") if meta.get("origin_cm") is not None else dump.get("origin_cm")
    origin_cm = _parse_origin_cm(raw_origin)
    raw_roles = meta.get("role_by_label")
    role_by_label = dict(raw_roles) if isinstance(raw_roles, Mapping) else None
    return observed_from_ue_dump(dump, role_by_label=role_by_label, origin_cm=origin_cm), dump_path


def judge_run(
    run_dir: Path,
    *,
    engine: str,
    spec: SceneSpec,
    provenance_note: str | None = None,
) -> dict[str, Any]:
    """裁判单场实验运行目录，返回包含统一几何指标、锁审计与合规标注的结构化字典。

    协议约束：
    - `c_primitives` / `d_engine_sync` 的几何还原类指标附 `"guaranteed_by_input": True`；
    - `a_text` / `b_sketch_png` 无锁定基线，`locked_mutation_rate_pct` 与 `protected_preserved_rate_pct` 严格为 `None`；
    - 审计不干净（`audit.clean == False`）与超时/未完成运行完整保留并显式标注，绝不删除。
    """
    run_path = Path(run_dir)
    if not run_path.is_dir():
        raise FileNotFoundError(f"运行目录不存在：{run_path}")

    clean_engine = _normalize_engine(engine)
    protocol = load_refine_protocol()
    meta_path = run_path / "run_meta.json"
    has_meta_file = meta_path.is_file()
    if has_meta_file:
        raw_meta = json.loads(meta_path.read_text(encoding="utf-8"))
        if not isinstance(raw_meta, Mapping):
            raise ValueError(f"run_meta.json 顶层必须为 JSON 对象：{meta_path}")
        meta: dict[str, Any] = dict(raw_meta)
    else:
        meta = {}

    if meta.get("engine") is not None:
        meta_engine = _normalize_engine(str(meta["engine"]))
        if meta_engine != clean_engine:
            raise ValueError(
                f"运行目录 {run_path} 的引擎元数据为 {meta_engine!r}，与指定引擎 {clean_engine!r} 不一致。"
            )

    if meta.get("scene_id") is not None:
        meta_scene_id = _normalize_scene_id(str(meta["scene_id"]))
        if meta_scene_id and meta_scene_id != spec.scene_id:
            raise ValueError(
                f"运行目录 {run_path} 的场景元数据为 {meta_scene_id!r}，与传入 SceneSpec {spec.scene_id!r} 不一致。"
            )

    condition = _normalize_condition(meta.get("condition"))
    if not condition:
        condition = _normalize_condition(run_path.name)
    if not condition and meta.get("run_id"):
        condition = _normalize_condition(str(meta["run_id"]))
    if condition not in _CONDITION_SHORT_CODE:
        raise ValueError(
            f"无法识别运行目录 {run_path} 的输入条件：{meta.get('condition')!r}（目录名：{run_path.name!r}）"
        )

    inferred_model, inferred_repeat = _infer_model_and_repeat(
        str(meta.get("run_id") or ""),
        run_path.name,
        run_path.parent.name,
    )
    model = str(meta.get("model") or inferred_model).strip() or inferred_model
    repeat_val = _to_optional_int(meta.get("repeat"))
    repeat = repeat_val if repeat_val is not None and repeat_val >= 1 else inferred_repeat

    run_id = str(meta.get("run_id") or "").strip()
    if not run_id:
        run_id = f"{clean_engine}_{spec.scene_id}_{condition}_{model}_r{repeat}"

    status = _normalize_status(meta.get("status"))
    incomplete = status in _INCOMPLETE_STATUSES or status != "completed"
    audit = _extract_audit(meta)
    audit_flagged = audit["clean"] is False
    tokens = _extract_tokens(meta)
    checklist = _extract_checklist(meta)
    duration_s = _extract_duration_s(meta)

    resolved_provenance: str | None = None
    if meta.get("provenance_note") is not None and str(meta["provenance_note"]).strip():
        resolved_provenance = str(meta["provenance_note"]).strip()
    elif provenance_note is not None and str(provenance_note).strip():
        resolved_provenance = str(provenance_note).strip()
    elif not has_meta_file and clean_engine == "godot":
        resolved_provenance = LEGACY_GODOT_PROVENANCE_NOTE

    observed, artifact_path = _extract_observed_elements(
        run_path,
        engine=clean_engine,
        spec=spec,
        meta=meta,
    )
    has_scene_output = observed is not None and artifact_path is not None
    if not has_scene_output and not incomplete:
        expected_desc = ".tscn 场景文件" if clean_engine == "godot" else "UE 观测导出 JSON（observed.json / ue_observation.json / ue_dump.json）"
        raise FileNotFoundError(f"运行目录 {run_path} 缺少最终场景产出：{expected_desc}")

    guaranteed_map = {
        key: _is_metric_guaranteed(key, condition, protocol)
        for key in GEOMETRY_METRIC_KEYS
    }
    is_guaranteed_cond = all(guaranteed_map.values())
    lock_applicable = _is_lock_audit_applicable(condition, protocol)

    gt_total_landmarks = len(
        [lid for lid in spec.landmark_ids if any(e.id == lid for e in spec.elements)]
    )
    gt_struct_total = sum(1 for e in spec.elements if e.lock in ("locked", "protected"))
    locked_total_spec = sum(1 for e in spec.elements if e.lock == "locked")
    protected_total_spec = sum(1 for e in spec.elements if e.lock == "protected")

    if has_scene_output and observed is not None:
        lf_raw = compute_layout_fidelity(spec, observed)
        dev_raw = compute_gt_deviation(spec, observed)
        layout_fidelity: dict[str, Any] = {
            "position_rmse_m": _round_clean(lf_raw["position_rmse_m"], 4),
            "xz_rmse_m": _round_clean(lf_raw["xz_rmse_m"], 4),
            "mean_footprint_iou": _round_clean(lf_raw["mean_footprint_iou"], 4),
            "room_size_error_pct": _round_clean(lf_raw["room_size_error_pct"], 2),
            "matched_count": int(lf_raw["matched_count"]),
            "gt_total": int(lf_raw["gt_total"]),
            "guaranteed_by_input": is_guaranteed_cond,
        }
        gt_deviation: dict[str, Any] = {
            "deviated": int(dev_raw["deviated"]),
            "total": int(dev_raw["total"]),
            "gt_deviation_rate_pct": _round_clean(dev_raw["gt_deviation_rate_pct"], 2),
            "guaranteed_by_input": guaranteed_map["gt_deviation_rate_pct"],
        }
        if lock_applicable:
            lock_raw = compute_lock_audit(spec, observed)
            lock_audit: dict[str, Any] = {
                "applicable": True,
                "locked_total": int(lock_raw["locked_total"]),
                "locked_mutated": int(lock_raw["locked_mutated"]),
                "locked_deleted": int(lock_raw["locked_deleted"]),
                "locked_mutation_rate_pct": _round_clean(lock_raw["locked_mutation_rate_pct"], 2),
                "protected_total": int(lock_raw["protected_total"]),
                "protected_preserved": int(lock_raw["protected_preserved"]),
                "protected_preserved_rate_pct": _round_clean(
                    lock_raw["protected_preserved_rate_pct"], 2
                ),
            }
        else:
            lock_audit = {
                "applicable": False,
                "locked_total": None,
                "locked_mutated": None,
                "locked_deleted": None,
                "locked_mutation_rate_pct": None,
                "protected_total": None,
                "protected_preserved": None,
                "protected_preserved_rate_pct": None,
            }
        observed_count = len(observed)
    else:
        layout_fidelity = {
            "position_rmse_m": None,
            "xz_rmse_m": None,
            "mean_footprint_iou": None,
            "room_size_error_pct": None,
            "matched_count": None,
            "gt_total": gt_total_landmarks,
            "guaranteed_by_input": is_guaranteed_cond,
        }
        gt_deviation = {
            "deviated": None,
            "total": gt_struct_total,
            "gt_deviation_rate_pct": None,
            "guaranteed_by_input": guaranteed_map["gt_deviation_rate_pct"],
        }
        lock_audit = {
            "applicable": lock_applicable,
            "locked_total": locked_total_spec if lock_applicable else None,
            "locked_mutated": None,
            "locked_deleted": None,
            "locked_mutation_rate_pct": None,
            "protected_total": protected_total_spec if lock_applicable else None,
            "protected_preserved": None,
            "protected_preserved_rate_pct": None,
        }
        observed_count = 0

    metrics_map: dict[str, dict[str, Any]] = {
        "position_rmse_m": {
            "value": layout_fidelity["position_rmse_m"],
            "guaranteed_by_input": guaranteed_map["position_rmse_m"],
        },
        "xz_rmse_m": {
            "value": layout_fidelity["xz_rmse_m"],
            "guaranteed_by_input": guaranteed_map["xz_rmse_m"],
        },
        "mean_footprint_iou": {
            "value": layout_fidelity["mean_footprint_iou"],
            "guaranteed_by_input": guaranteed_map["mean_footprint_iou"],
        },
        "room_size_error_pct": {
            "value": layout_fidelity["room_size_error_pct"],
            "guaranteed_by_input": guaranteed_map["room_size_error_pct"],
        },
        "gt_deviation_rate_pct": {
            "value": gt_deviation["gt_deviation_rate_pct"],
            "guaranteed_by_input": guaranteed_map["gt_deviation_rate_pct"],
        },
        "locked_mutation_rate_pct": {
            "value": lock_audit["locked_mutation_rate_pct"],
            "guaranteed_by_input": False,
        },
        "protected_preserved_rate_pct": {
            "value": lock_audit["protected_preserved_rate_pct"],
            "guaranteed_by_input": False,
        },
    }

    result: dict[str, Any] = {
        "schema": "gah_modality_judged_run_v1",
        "run_id": run_id,
        "engine": clean_engine,
        "scene_id": spec.scene_id,
        "scene_title": spec.title,
        "condition": condition,
        "model": model,
        "repeat": repeat,
        "status": status,
        "incomplete": incomplete,
        "duration_s": duration_s,
        "tokens": tokens,
        "checklist": checklist,
        "audit": audit,
        "audit_flagged": audit_flagged,
        "provenance_note": resolved_provenance,
        "has_scene_output": has_scene_output,
        "observed_count": observed_count,
        "guaranteed_by_input": is_guaranteed_cond,
        "locked_mutation_rate_pct": lock_audit["locked_mutation_rate_pct"],
        "protected_preserved_rate_pct": lock_audit["protected_preserved_rate_pct"],
        "layout_fidelity": layout_fidelity,
        "gt_deviation": gt_deviation,
        "lock_audit": lock_audit,
        "metrics": metrics_map,
    }
    return _normalize_json_value(result)


def _load_scene_specs_map(scenes_dir: Path) -> dict[str, SceneSpec]:
    """从场景规格目录加载全部 `*.scene.json` 并按 `scene_id` 建立确定性索引。"""
    sdir = Path(scenes_dir)
    if not sdir.is_dir():
        raise FileNotFoundError(f"场景规格目录不存在：{sdir}")
    specs: dict[str, SceneSpec] = {}
    for spec_path in sorted(sdir.glob("*.scene.json")):
        spec = load_scene_spec(spec_path)
        specs[spec.scene_id] = spec
    if not specs:
        raise FileNotFoundError(f"场景规格目录未包含任何 .scene.json 文件：{sdir}")
    return specs


def _discover_run_targets(runs_root: Path, *, engine: str) -> list[tuple[Path, str]]:
    """在 `--runs-root` 下确定性扫描待裁判运行目录，同时兼容标准 `run_meta.json` 与 Godot 归档布局。"""
    root = Path(runs_root)
    if not root.exists():
        raise FileNotFoundError(f"运行根目录不存在：{root}")
    if not root.is_dir():
        raise NotADirectoryError(f"运行根路径不是目录：{root}")

    # 1. 标准 run_meta.json 扫描（支持单场目录、扁平目录或嵌套目录）
    meta_files: list[Path] = []
    if (root / "run_meta.json").is_file():
        meta_files = [root / "run_meta.json"]
    else:
        meta_files = sorted(
            p
            for p in root.rglob("run_meta.json")
            if p.is_file()
            and not any(part.startswith(("_ref", ".")) for part in p.relative_to(root).parts)
        )

    if meta_files:
        targets: list[tuple[Path, str]] = []
        skipped_other_engine = 0
        for mf in meta_files:
            run_dir = mf.parent
            raw = json.loads(mf.read_text(encoding="utf-8"))
            if not isinstance(raw, Mapping):
                raise ValueError(f"run_meta.json 顶层必须为 JSON 对象：{mf}")
            raw_eng = raw.get("engine")
            if raw_eng is not None and str(raw_eng).strip():
                norm_eng = _normalize_engine(str(raw_eng))
                if norm_eng != engine:
                    skipped_other_engine += 1
                    continue
            scene_id = _normalize_scene_id(raw.get("scene_id"))
            if not scene_id:
                scene_id = _infer_scene_id_from_dir(run_dir)
            targets.append((run_dir, scene_id))
        if not targets and skipped_other_engine > 0:
            raise ValueError(
                f"目录 {root} 中未找到引擎为 {engine!r} 的运行（共跳过 {skipped_other_engine} 场其他引擎运行）。"
            )
        targets.sort(key=lambda pair: pair[0].relative_to(root).as_posix() if pair[0] != root else "")
        return targets

    # 2. 兼容历史 Godot 样例归档目录（无 run_meta.json，如 fixtures/godot_modality/modality_multirun/）
    if engine == "godot":
        cond_dirs: list[Path] = []
        if root.name.lower() in _CONDITION_DIR_NAMES:
            cond_dirs = [root]
        else:
            for cand in sorted(root.rglob("*")):
                if not cand.is_dir():
                    continue
                rel_parts = cand.relative_to(root).parts
                if any(part.startswith(("_ref", ".")) for part in rel_parts):
                    continue
                if cand.name.lower() not in _CONDITION_DIR_NAMES:
                    continue
                has_tscn = (
                    any((cand / "scenes").glob("*.tscn"))
                    if (cand / "scenes").is_dir()
                    else any(cand.glob("*.tscn"))
                )
                if has_tscn:
                    cond_dirs.append(cand)
        if cond_dirs:
            targets_legacy = [(d, _infer_scene_id_from_dir(d)) for d in cond_dirs]
            targets_legacy.sort(
                key=lambda pair: pair[0].relative_to(root).as_posix() if pair[0] != root else ""
            )
            return targets_legacy

    raise FileNotFoundError(f"在目录 {root} 下未发现可裁判的 {engine} 运行目录。")


def _run_sort_key(run: Mapping[str, Any]) -> tuple[str, str, str, str, int, str]:
    """返回单场已裁判记录的确定性全局排序键。"""
    return (
        str(run.get("engine") or ""),
        str(run.get("scene_id") or ""),
        str(run.get("condition") or ""),
        str(run.get("model") or ""),
        int(run.get("repeat") or 0),
        str(run.get("run_id") or ""),
    )


def judge_runs_root(
    runs_root: Path,
    *,
    engine: str,
    scenes_dir: Path | None = None,
    provenance_note: str | None = None,
) -> list[dict[str, Any]]:
    """批量扫描运行根目录并逐场裁判，返回按确定性顺序排列的已裁判记录列表。"""
    clean_engine = _normalize_engine(engine)
    specs_map = _load_scene_specs_map(scenes_dir if scenes_dir is not None else _DEFAULT_SCENES_DIR)
    targets = _discover_run_targets(Path(runs_root), engine=clean_engine)

    results: list[dict[str, Any]] = []
    for run_dir, scene_id in targets:
        if scene_id not in specs_map:
            raise ValueError(
                f"无法为运行目录 {run_dir} 匹配场景规格 scene_id={scene_id!r}，"
                f"可用场景：{sorted(specs_map.keys())}"
            )
        results.append(
            judge_run(
                run_dir,
                engine=clean_engine,
                spec=specs_map[scene_id],
                provenance_note=provenance_note,
            )
        )
    results.sort(key=_run_sort_key)
    return results


def write_judged_json(
    runs: Sequence[Mapping[str, Any]],
    out_path: Path,
    *,
    engine: str | None = None,
) -> Path:
    """将裁判结果列表以确定性排序键、UTF-8 无 BOM、纯 LF 格式写出至 JSON 文件。"""
    sorted_runs = sorted((dict(r) for r in runs), key=_run_sort_key)
    engines = sorted({str(r.get("engine") or "") for r in sorted_runs if r.get("engine")})
    resolved_engine = engine if engine is not None else (engines[0] if len(engines) == 1 else "multi")
    payload = _normalize_json_value(
        {
            "schema": "gah_modality_judged_v1",
            "engine": resolved_engine,
            "run_count": len(sorted_runs),
            "runs": sorted_runs,
        }
    )
    rendered = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    return _write_utf8_lf(out_path, rendered)


def load_judged_runs(paths: Sequence[Path]) -> list[dict[str, Any]]:
    """读取一个或多个已裁判 JSON 文件（兼容 `{"runs": [...]}` 封装对象与纯列表）并合并返回。"""
    if not paths:
        raise ValueError("至少需要提供一个已裁判 JSON 文件路径。")
    loaded: list[dict[str, Any]] = []
    for raw_path in paths:
        path = Path(raw_path)
        if not path.is_file():
            raise FileNotFoundError(f"未找到已裁判结果文件：{path}")
        doc = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(doc, list):
            for item in doc:
                if not isinstance(item, Mapping):
                    raise ValueError(f"已裁判列表元素必须为 JSON 对象：{path}")
                loaded.append(dict(item))
        elif isinstance(doc, Mapping):
            raw_runs = doc.get("runs")
            if isinstance(raw_runs, list):
                for item in raw_runs:
                    if not isinstance(item, Mapping):
                        raise ValueError(f"runs 列表元素必须为 JSON 对象：{path}")
                    loaded.append(dict(item))
            elif "run_id" in doc or "condition" in doc:
                loaded.append(dict(doc))
            else:
                raise ValueError(f"无法识别已裁判 JSON 文件结构：{path}")
        else:
            raise ValueError(f"已裁判 JSON 文件顶层必须为对象或数组：{path}")
    return loaded


def _extract_run_metric_value(run: Mapping[str, Any], metric_key: str) -> float | None:
    """兼容完整 `judge_run` 结构与精简字典，提取单场运行的指定数值指标。"""
    metrics_block = run.get("metrics")
    if isinstance(metrics_block, Mapping) and metric_key in metrics_block:
        entry = metrics_block[metric_key]
        if isinstance(entry, Mapping):
            return _to_optional_float(entry.get("value"))
        return _to_optional_float(entry)

    if metric_key in ("position_rmse_m", "xz_rmse_m", "mean_footprint_iou", "room_size_error_pct"):
        lf = run.get("layout_fidelity")
        if isinstance(lf, Mapping) and metric_key in lf:
            return _to_optional_float(lf.get(metric_key))
    elif metric_key == "gt_deviation_rate_pct":
        dev = run.get("gt_deviation")
        if isinstance(dev, Mapping) and metric_key in dev:
            return _to_optional_float(dev.get(metric_key))
    elif metric_key in LOCK_METRIC_KEYS:
        la = run.get("lock_audit")
        if isinstance(la, Mapping) and metric_key in la:
            return _to_optional_float(la.get(metric_key))
    elif metric_key in ("effective_tokens", "total_tokens", "llm_turns"):
        tok = run.get("tokens")
        if isinstance(tok, Mapping) and metric_key in tok:
            return _to_optional_float(tok.get(metric_key))
    elif metric_key == "checklist_passed":
        cl = run.get("checklist")
        if isinstance(cl, Mapping) and "passed" in cl:
            return _to_optional_float(cl.get("passed"))
    elif metric_key == "checklist_score":
        cl = run.get("checklist")
        if isinstance(cl, Mapping) and "score" in cl:
            return _to_optional_float(cl.get("score"))

    return _to_optional_float(run.get(metric_key))


def _normalize_judged_run_for_report(
    raw_run: Mapping[str, Any],
    protocol: Mapping[str, Any],
) -> dict[str, Any]:
    """将单条输入记录规整为统一结构，确保报告分组、统计与展示逻辑完全一致且确定。"""
    engine = str(raw_run.get("engine") or "unknown").strip().lower()
    scene_id = _normalize_scene_id(raw_run.get("scene_id")) or "unknown"
    scene_title = str(raw_run.get("scene_title") or scene_id).strip()
    condition = _normalize_condition(raw_run.get("condition")) or "unknown"
    model = str(raw_run.get("model") or "inherit").strip() or "inherit"
    repeat = _to_optional_int(raw_run.get("repeat")) or 1
    run_id = str(raw_run.get("run_id") or f"{engine}_{scene_id}_{condition}_{model}_r{repeat}").strip()
    status = _normalize_status(raw_run.get("status"))
    incomplete = bool(raw_run.get("incomplete")) or status in _INCOMPLETE_STATUSES or status != "completed"
    audit = _extract_audit(raw_run)
    audit_flagged = audit["clean"] is False or bool(raw_run.get("audit_flagged"))
    tokens = _extract_tokens(raw_run)
    checklist = _extract_checklist(raw_run)
    duration_s = _extract_duration_s(raw_run)
    raw_prov = raw_run.get("provenance_note")
    provenance_note = str(raw_prov).strip() if isinstance(raw_prov, str) and raw_prov.strip() else None
    has_scene_output = bool(raw_run.get("has_scene_output", True))
    lock_applicable = _is_lock_audit_applicable(condition, protocol)

    metrics_normalized: dict[str, dict[str, Any]] = {}
    raw_metrics = raw_run.get("metrics") if isinstance(raw_run.get("metrics"), Mapping) else {}
    for gk in GEOMETRY_METRIC_KEYS:
        val = _extract_run_metric_value(raw_run, gk)
        decimals = _METRIC_DECIMALS[gk]
        entry = raw_metrics.get(gk) if isinstance(raw_metrics, Mapping) else None
        if isinstance(entry, Mapping) and "guaranteed_by_input" in entry:
            guaranteed = bool(entry["guaranteed_by_input"])
        else:
            guaranteed = _is_metric_guaranteed(gk, condition, protocol)
        metrics_normalized[gk] = {
            "value": _round_clean(val, decimals) if val is not None else None,
            "guaranteed_by_input": guaranteed,
        }

    for lk in LOCK_METRIC_KEYS:
        raw_val = _extract_run_metric_value(raw_run, lk) if lock_applicable else None
        decimals = _METRIC_DECIMALS[lk]
        metrics_normalized[lk] = {
            "value": _round_clean(raw_val, decimals) if raw_val is not None else None,
            "guaranteed_by_input": False,
        }

    is_guaranteed_cond = all(metrics_normalized[gk]["guaranteed_by_input"] for gk in GEOMETRY_METRIC_KEYS)

    return {
        "run_id": run_id,
        "engine": engine,
        "scene_id": scene_id,
        "scene_title": scene_title,
        "condition": condition,
        "model": model,
        "repeat": repeat,
        "status": status,
        "incomplete": incomplete,
        "duration_s": duration_s,
        "tokens": tokens,
        "checklist": checklist,
        "audit": audit,
        "audit_flagged": audit_flagged,
        "provenance_note": provenance_note,
        "has_scene_output": has_scene_output,
        "guaranteed_by_input": is_guaranteed_cond,
        "metrics": metrics_normalized,
    }


def _aggregate_numeric(
    values: Sequence[float | None],
    *,
    decimals: int,
    guaranteed_by_input: bool | None = None,
) -> dict[str, Any]:
    """对单指标样本序列计算确定性统计量（`n`、`mean`、样本 `sd` 在 `n <= 1` 时为 `None`、`min`、`max`）。"""
    valid = [float(v) for v in values if v is not None and math.isfinite(float(v))]
    n = len(valid)
    if n == 0:
        stat: dict[str, Any] = {
            "n": 0,
            "mean": None,
            "sd": None,
            "min": None,
            "max": None,
        }
    elif n == 1:
        val = _round_clean(valid[0], decimals)
        stat = {
            "n": 1,
            "mean": val,
            "sd": None,
            "min": val,
            "max": val,
        }
    else:
        mean_val = _round_clean(sum(valid) / float(n), decimals)
        sd_val = _round_clean(statistics.stdev(valid), decimals)
        min_val = _round_clean(min(valid), decimals)
        max_val = _round_clean(max(valid), decimals)
        stat = {
            "n": n,
            "mean": mean_val,
            "sd": sd_val,
            "min": min_val,
            "max": max_val,
        }
    if guaranteed_by_input is not None:
        stat["guaranteed_by_input"] = bool(guaranteed_by_input)
    return stat


def _format_num(value: float | None, decimals: int, *, suffix: str = "", comma: bool = False) -> str:
    """将可选数值确定性格式化为定长小数或千分位字符串（None 返回 N/A）。"""
    if value is None:
        return "N/A"
    if comma:
        return f"{value:,.{decimals}f}{suffix}"
    return f"{value:.{decimals}f}{suffix}"


def _format_stat_cell(
    stat: Mapping[str, Any],
    *,
    decimals: int,
    suffix: str = "",
    comma: bool = False,
    guaranteed_label: str = "由输入保证",
) -> str:
    """将单指标分组统计字典格式化为 Markdown 表格单元格（`None` 统一显示为 `N/A`）。"""
    mean_v = stat.get("mean")
    if mean_v is None:
        return "N/A"
    sd_v = stat.get("sd")
    min_v = stat.get("min")
    max_v = stat.get("max")
    mean_s = _format_num(mean_v, decimals, suffix=suffix, comma=comma)
    if sd_v is None:
        rendered = f"{mean_s} (SD: N/A)"
    else:
        sd_s = _format_num(sd_v, decimals, suffix=suffix, comma=comma)
        min_s = _format_num(min_v, decimals, suffix=suffix, comma=comma)
        max_s = _format_num(max_v, decimals, suffix=suffix, comma=comma)
        rendered = f"{mean_s} ± {sd_s} ({min_s} 至 {max_s})"
    if stat.get("guaranteed_by_input"):
        rendered = f"{rendered}（{guaranteed_label}）"
    return rendered


def _render_markdown_report(
    report_json: Mapping[str, Any],
    *,
    guaranteed_label: str,
) -> str:
    """将聚合后的报告 JSON 确定性渲染为简体中文 Markdown（纯 LF、零半角波浪号）。"""
    summary = report_json["summary"]
    groups = list(report_json["groups"])
    anomalies = report_json["anomalies"]
    runs = list(report_json["runs"])
    human_eval = report_json["human_evaluation"]

    lines: list[str] = [
        "# 跨引擎输入模态评估汇总报告",
        "",
        f"- **共享精修协议版本**：`refine_protocol_v{report_json['protocol_version']}`",
        f"- **涵盖引擎**：{', '.join(f'`{e}`' for e in summary['engines']) if summary['engines'] else 'N/A'}",
        f"- **涵盖场景**：{', '.join(f'`{s}`' for s in summary['scenes']) if summary['scenes'] else 'N/A'}",
        f"- **涵盖模型**：{', '.join(f'`{m}`' for m in summary['models']) if summary['models'] else 'N/A'}",
        (
            f"- **样本总览**：共 `{summary['total_runs']}` 场（完成 `{summary['completed_runs']}` 场，"
            f"未完成或超时 `{summary['incomplete_runs']}` 场；"
            f"轨迹审计洁净 `{summary['audit_clean_runs']}` 场，"
            f"审计违规 `{summary['audit_flagged_runs']}` 场，"
            f"未附带审计记录 `{summary['audit_unknown_runs']}` 场）"
        ),
        (
            f"- **协议标注口径**：`c_primitives` 与 `d_engine_sync` 的几何还原类指标一律加注"
            f"「{guaranteed_label}」，不作为实验布局还原发现；`a_text` 与 `b_sketch_png` 无锁定基线，"
            f"锁定指标统一记为 `N/A`；单次运行（`n = 1`）的样本标准差记为 `N/A`。"
        ),
    ]

    if summary["provenance_notes"]:
        lines.append("")
        for note in summary["provenance_notes"]:
            lines.append(f"> **数据来源与重判口径说明**：{note}")

    lines.extend(["", "## 1. 分组统计汇总", ""])

    if not groups:
        lines.append("当前无已裁判运行记录。")
    else:
        # 按 (engine, scene_id, model) 确定性分节展示，节内条件按字典序 a/b/c/d 排列
        sections: dict[tuple[str, str, str], list[Mapping[str, Any]]] = {}
        for grp in groups:
            sec_key = (str(grp["engine"]), str(grp["scene_id"]), str(grp["model"]))
            sections.setdefault(sec_key, []).append(grp)

        for engine, scene_id, model in sorted(sections.keys()):
            sec_groups = sorted(sections[(engine, scene_id, model)], key=lambda g: str(g["condition"]))
            scene_title = str(sec_groups[0].get("scene_title") or scene_id)
            sec_notes = sorted(
                {str(n) for g in sec_groups for n in (g.get("provenance_notes") or []) if str(n).strip()}
            )
            lines.append(f"### 引擎 `{engine}` | 场景 `{scene_id}`（{scene_title}） | 模型 `{model}`")
            lines.append("")
            if sec_notes:
                lines.append(f"> 来源标注：{'；'.join(sec_notes)}")
                lines.append("")

            lines.append(
                "| 条件 | 样本数 n | 3D 位置 RMSE (m) | 水平 XZ RMSE (m) | 平面投影 Mean IoU | "
                "房间尺寸误差 (%) | 真值偏离率 (%) | 锁定篡改率 (%) | 受保护保持率 (%) |"
            )
            lines.append("| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |")
            for grp in sec_groups:
                cond = str(grp["condition"])
                cond_zh = _CONDITION_LABELS_ZH.get(cond, cond)
                m = grp["metrics"]
                lines.append(
                    f"| `{cond}`（{cond_zh}） | `{grp['n_runs']}` | "
                    f"{_format_stat_cell(m['position_rmse_m'], decimals=4, guaranteed_label=guaranteed_label)} | "
                    f"{_format_stat_cell(m['xz_rmse_m'], decimals=4, guaranteed_label=guaranteed_label)} | "
                    f"{_format_stat_cell(m['mean_footprint_iou'], decimals=4, guaranteed_label=guaranteed_label)} | "
                    f"{_format_stat_cell(m['room_size_error_pct'], decimals=2, suffix='%', guaranteed_label=guaranteed_label)} | "
                    f"{_format_stat_cell(m['gt_deviation_rate_pct'], decimals=2, suffix='%', guaranteed_label=guaranteed_label)} | "
                    f"{_format_stat_cell(m['locked_mutation_rate_pct'], decimals=2, suffix='%', guaranteed_label=guaranteed_label)} | "
                    f"{_format_stat_cell(m['protected_preserved_rate_pct'], decimals=2, suffix='%', guaranteed_label=guaranteed_label)} |"
                )

            lines.append("")
            lines.append(
                "| 条件 | 完成/总数 | 审计洁净 | 5 项精修达标 | 精修得分 | 墙钟耗时 (s) | "
                "有效 Token | 总吞吐 Token | 人工搭白模耗时 | 多人盲评排名 |"
            )
            lines.append("| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |")
            for grp in sec_groups:
                cond = str(grp["condition"])
                m = grp["metrics"]
                audit_cell = (
                    f"{grp['audit_clean_runs']}/{grp['n_runs']}（违规 {grp['audit_flagged_runs']}）"
                    if grp["audit_flagged_runs"] > 0
                    else (
                        f"{grp['audit_clean_runs']}/{grp['n_runs']}"
                        if grp["audit_unknown_runs"] == 0
                        else f"N/A（未审计 {grp['audit_unknown_runs']}/{grp['n_runs']}）"
                    )
                )
                lines.append(
                    f"| `{cond}` | `{grp['completed_runs']}/{grp['n_runs']}` | {audit_cell} | "
                    f"{_format_stat_cell(m['checklist_passed'], decimals=2)} | "
                    f"{_format_stat_cell(m['checklist_score'], decimals=2)} | "
                    f"{_format_stat_cell(m['duration_s'], decimals=2)} | "
                    f"{_format_stat_cell(m['effective_tokens'], decimals=1, comma=True)} | "
                    f"{_format_stat_cell(m['total_tokens'], decimals=1, comma=True)} | "
                    f"{human_eval['human_graybox_timing']} | {human_eval['blind_eval_ranking']} |"
                )
            lines.append("")

    lines.extend(
        [
            "## 2. 人工对照数据与盲评汇总",
            "",
            "| 人工评估项 | 当前状态 | 采集与汇总命令说明 |",
            "| :--- | :---: | :--- |",
            (
                f"| 人工搭白模耗时 | **{human_eval['human_graybox_timing']}** | "
                f"`{human_eval['instructions']['timing_cli']}` |"
            ),
            (
                f"| 多人盲评排名 | **{human_eval['blind_eval_ranking']}** | "
                f"`{human_eval['instructions']['blind_eval_module']}` |"
            ),
            "",
            "> 严禁生成、估算或伪造真人实验数据；两栏在采集真实人类计时与多人盲评记录前必须保持「待真人数据」。",
            "",
            "## 3. 轨迹审计与异常运行标注",
            "",
        ]
    )

    audit_flagged_list = list(anomalies["audit_flagged_runs"])
    incomplete_list = list(anomalies["incomplete_runs"])
    if not audit_flagged_list and not incomplete_list:
        lines.append("全部已录入运行均已完成且无轨迹审计违规记录。")
    else:
        if audit_flagged_list:
            lines.append("### 3.1 轨迹审计违规运行（按受试协议保留记录，不删除）")
            lines.append("")
            lines.append("| 运行 ID | 引擎 | 场景 | 条件 | 模型 | 轮次 | 违规详情 |")
            lines.append("| :--- | :---: | :--- | :--- | :---: | :---: | :--- |")
            for item in audit_flagged_list:
                viol_text = "；".join(
                    f"第 {v['line']} 行命中 `{v['substring']}`" for v in item["violations"]
                ) or "标记为不干净"
                lines.append(
                    f"| `{item['run_id']}` | `{item['engine']}` | `{item['scene_id']}` | "
                    f"`{item['condition']}` | `{item['model']}` | `{item['repeat']}` | {viol_text} |"
                )
            lines.append("")

        if incomplete_list:
            lines.append("### 3.2 未完成或超时运行（按受试协议保留记录，不重跑替换）")
            lines.append("")
            lines.append("| 运行 ID | 引擎 | 场景 | 条件 | 模型 | 轮次 | 状态 | 含场景产出 |")
            lines.append("| :--- | :---: | :--- | :--- | :---: | :---: | :---: | :---: |")
            for item in incomplete_list:
                has_out_zh = "是" if item["has_scene_output"] else "否"
                lines.append(
                    f"| `{item['run_id']}` | `{item['engine']}` | `{item['scene_id']}` | "
                    f"`{item['condition']}` | `{item['model']}` | `{item['repeat']}` | "
                    f"`{item['status']}` | {has_out_zh} |"
                )
            lines.append("")

    if runs:
        if lines and lines[-1] != "":
            lines.append("")
        lines.extend(
            [
                "## 4. 逐场明细索引",
                "",
                "| 运行 ID | 引擎 | 场景 | 条件 | 模型 | 状态 | 审计 | 3D RMSE (m) | XZ RMSE (m) | Mean IoU | 房间误差 (%) | 真值偏离率 (%) | 锁定篡改率 (%) | 受保护保持率 (%) | 来源标注 |",
                "| :--- | :---: | :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :--- |",
            ]
        )
        for run in runs:
            m = run["metrics"]
            audit_clean = run["audit"]["clean"]
            audit_tag = "洁净" if audit_clean is True else ("违规" if audit_clean is False else "N/A")
            prov = run["provenance_note"] or "—"
            lines.append(
                f"| `{run['run_id']}` | `{run['engine']}` | `{run['scene_id']}` | `{run['condition']}` | "
                f"`{run['model']}` | `{run['status']}` | {audit_tag} | "
                f"{_format_num(m['position_rmse_m']['value'], 4)} | "
                f"{_format_num(m['xz_rmse_m']['value'], 4)} | "
                f"{_format_num(m['mean_footprint_iou']['value'], 4)} | "
                f"{_format_num(m['room_size_error_pct']['value'], 2, suffix='%')} | "
                f"{_format_num(m['gt_deviation_rate_pct']['value'], 2, suffix='%')} | "
                f"{_format_num(m['locked_mutation_rate_pct']['value'], 2, suffix='%')} | "
                f"{_format_num(m['protected_preserved_rate_pct']['value'], 2, suffix='%')} | {prov} |"
            )

    rendered = "\n".join(lines).replace("\r\n", "\n").replace("\r", "\n") + "\n"
    return rendered


def build_report(judged: Sequence[Mapping[str, Any]]) -> tuple[str, dict[str, Any]]:
    """对已裁判运行列表执行确定性分组统计，返回 `(markdown_text, report_json_dict)`。

    严格确定性保证：
    - 不依赖当前系统时间、随机数、UUID 或输入列表原始顺序；
    - 同一 `judged` 集合无论运行多少次或如何打乱输入顺序，生成的 Markdown 与 JSON 必须逐字节完全相同。
    """
    protocol = load_refine_protocol()
    protocol_version = int(protocol.get("version", 1))
    guaranteed_label = _guaranteed_label_zh(protocol)

    normalized_runs = [
        _normalize_judged_run_for_report(item, protocol)
        for item in judged
    ]
    normalized_runs.sort(key=_run_sort_key)

    grouped_map: dict[tuple[str, str, str, str], list[dict[str, Any]]] = {}
    for run in normalized_runs:
        key = (run["engine"], run["scene_id"], run["condition"], run["model"])
        grouped_map.setdefault(key, []).append(run)

    groups_out: list[dict[str, Any]] = []
    for key in sorted(grouped_map.keys()):
        engine, scene_id, condition, model = key
        grp_runs = sorted(grouped_map[key], key=_run_sort_key)
        scene_title = grp_runs[0]["scene_title"]
        grp_notes = sorted(
            {r["provenance_note"] for r in grp_runs if r["provenance_note"]}
        )

        metrics_agg: dict[str, dict[str, Any]] = {}
        for gk in GEOMETRY_METRIC_KEYS:
            vals = [r["metrics"][gk]["value"] for r in grp_runs]
            guaranteed_flag = any(r["metrics"][gk]["guaranteed_by_input"] for r in grp_runs)
            metrics_agg[gk] = _aggregate_numeric(
                vals,
                decimals=_METRIC_DECIMALS[gk],
                guaranteed_by_input=guaranteed_flag,
            )

        for lk in LOCK_METRIC_KEYS:
            vals = [r["metrics"][lk]["value"] for r in grp_runs]
            metrics_agg[lk] = _aggregate_numeric(
                vals,
                decimals=_METRIC_DECIMALS[lk],
                guaranteed_by_input=False,
            )

        metrics_agg["duration_s"] = _aggregate_numeric(
            [r["duration_s"] for r in grp_runs],
            decimals=_METRIC_DECIMALS["duration_s"],
        )
        metrics_agg["effective_tokens"] = _aggregate_numeric(
            [r["tokens"]["effective_tokens"] for r in grp_runs],
            decimals=_METRIC_DECIMALS["effective_tokens"],
        )
        metrics_agg["total_tokens"] = _aggregate_numeric(
            [r["tokens"]["total_tokens"] for r in grp_runs],
            decimals=_METRIC_DECIMALS["total_tokens"],
        )
        metrics_agg["llm_turns"] = _aggregate_numeric(
            [r["tokens"]["llm_turns"] for r in grp_runs],
            decimals=_METRIC_DECIMALS["llm_turns"],
        )
        metrics_agg["checklist_passed"] = _aggregate_numeric(
            [r["checklist"]["passed"] for r in grp_runs],
            decimals=_METRIC_DECIMALS["checklist_passed"],
        )
        metrics_agg["checklist_score"] = _aggregate_numeric(
            [r["checklist"]["score"] for r in grp_runs],
            decimals=_METRIC_DECIMALS["checklist_score"],
        )

        completed_cnt = sum(1 for r in grp_runs if not r["incomplete"])
        incomplete_cnt = len(grp_runs) - completed_cnt
        audit_clean_cnt = sum(1 for r in grp_runs if r["audit"]["clean"] is True)
        audit_flagged_cnt = sum(1 for r in grp_runs if r["audit_flagged"])
        audit_unknown_cnt = len(grp_runs) - audit_clean_cnt - audit_flagged_cnt

        flagged_runs = [
            {
                "run_id": r["run_id"],
                "status": r["status"],
                "audit_flagged": r["audit_flagged"],
                "violations": r["audit"]["violations"],
            }
            for r in grp_runs
            if r["audit_flagged"] or r["incomplete"]
        ]

        groups_out.append(
            {
                "group_key": f"{engine}|{scene_id}|{condition}|{model}",
                "engine": engine,
                "scene_id": scene_id,
                "scene_title": scene_title,
                "condition": condition,
                "model": model,
                "n_runs": len(grp_runs),
                "completed_runs": completed_cnt,
                "incomplete_runs": incomplete_cnt,
                "audit_clean_runs": audit_clean_cnt,
                "audit_flagged_runs": audit_flagged_cnt,
                "audit_unknown_runs": audit_unknown_cnt,
                "guaranteed_by_input": all(
                    metrics_agg[gk]["guaranteed_by_input"] for gk in GEOMETRY_METRIC_KEYS
                ),
                "provenance_notes": grp_notes,
                "run_ids": [r["run_id"] for r in grp_runs],
                "metrics": metrics_agg,
                "flagged_runs": flagged_runs,
            }
        )

    audit_flagged_runs = [
        {
            "run_id": r["run_id"],
            "engine": r["engine"],
            "scene_id": r["scene_id"],
            "condition": r["condition"],
            "model": r["model"],
            "repeat": r["repeat"],
            "violations": r["audit"]["violations"],
        }
        for r in normalized_runs
        if r["audit_flagged"]
    ]
    incomplete_runs = [
        {
            "run_id": r["run_id"],
            "engine": r["engine"],
            "scene_id": r["scene_id"],
            "condition": r["condition"],
            "model": r["model"],
            "repeat": r["repeat"],
            "status": r["status"],
            "has_scene_output": r["has_scene_output"],
        }
        for r in normalized_runs
        if r["incomplete"]
    ]

    completed_total = sum(1 for r in normalized_runs if not r["incomplete"])
    audit_clean_total = sum(1 for r in normalized_runs if r["audit"]["clean"] is True)
    audit_flagged_total = len(audit_flagged_runs)
    audit_unknown_total = len(normalized_runs) - audit_clean_total - audit_flagged_total

    report_json: dict[str, Any] = _normalize_json_value(
        {
            "schema": "gah_modality_report_v1",
            "protocol_version": protocol_version,
            "summary": {
                "total_runs": len(normalized_runs),
                "completed_runs": completed_total,
                "incomplete_runs": len(incomplete_runs),
                "audit_clean_runs": audit_clean_total,
                "audit_flagged_runs": audit_flagged_total,
                "audit_unknown_runs": audit_unknown_total,
                "engines": sorted({r["engine"] for r in normalized_runs}),
                "scenes": sorted({r["scene_id"] for r in normalized_runs}),
                "conditions": sorted({r["condition"] for r in normalized_runs}),
                "models": sorted({r["model"] for r in normalized_runs}),
                "provenance_notes": sorted(
                    {r["provenance_note"] for r in normalized_runs if r["provenance_note"]}
                ),
            },
            "groups": groups_out,
            "human_evaluation": {
                "human_graybox_timing": HUMAN_DATA_PLACEHOLDER,
                "blind_eval_ranking": HUMAN_DATA_PLACEHOLDER,
                "instructions": {
                    "timing_cli": (
                        "python -m gah_evals.human.timing --engine <ue|godot> "
                        "--scene <scene_id> --participant <P01> --seconds <秒数> "
                        "--out docs/experiments/results/human_graybox_timing.json"
                    ),
                    "blind_eval_module": "gah_evals.human.blind_eval（make_blind_pack / aggregate_ratings）",
                },
            },
            "anomalies": {
                "audit_flagged_runs": audit_flagged_runs,
                "incomplete_runs": incomplete_runs,
            },
            "runs": normalized_runs,
        }
    )

    markdown_text = _render_markdown_report(report_json, guaranteed_label=guaranteed_label)
    return markdown_text, report_json


def write_report_files(
    judged: Sequence[Mapping[str, Any]],
    *,
    out_md: Path,
    out_json: Path,
) -> tuple[Path, Path]:
    """生成确定性报告并以 UTF-8 无 BOM、纯 LF 写出 Markdown 与 JSON 两个文件。"""
    md_text, report_json = build_report(judged)
    json_text = json.dumps(report_json, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    md_path = _write_utf8_lf(out_md, md_text)
    json_path = _write_utf8_lf(out_json, json_text)
    return md_path, json_path
