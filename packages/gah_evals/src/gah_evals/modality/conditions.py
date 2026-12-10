"""跨引擎四种输入条件（a/b/c/d）的受试输入材料生成与基准提示词渲染。

核心职责：
1. 以 `docs/experiments/prompts/<scene_id>/<condition>.md` 作为单一提示词真源，
   结合目标引擎（`ue` / `godot`）坐标约定与 `gah_core.protocol.load_refine_protocol()`
   的统一 5 项精修清单，动态组装每场实验的 `prompt.md`。
2. `a_text` 严格逐字保留旧 Godot 实验正文，仅在固定区块标记之后追加本引擎坐标约定说明与
   统一 5 项精修清单。
3. `b_sketch_png` 按字节原样复制同一份人类俯视草图 PNG，保证 UE 与 Godot 跨引擎 SHA-256 一致。
4. `c_primitives` 生成结构图元 JSON：Godot 保持 IR 右手米制坐标；UE 严格通过
   `gah_ir.frames.ir_to_ue_*` 换算为厘米左手系并支持叠加 `origin_cm` 分区偏移。
5. `d_engine_sync` 生成锁定接力上下文 JSON，按 `locked` / `protected` / `editable` 分组，
   附带动态容差、不可破坏红线与 UE 白模标签规范。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import json
from pathlib import Path
from typing import Any, Literal

from gah_ir.frames import Vec3, ir_to_ue_extent, ir_to_ue_point, ir_to_ue_yaw_deg

from .scene_spec import (
    ElementSpec,
    RayCheck,
    SceneSpec,
    _normalize_json_value,
    _round_float6,
)
from .ue_io import _parse_vec3, _validate_prefix

__all__ = [
    "CHECKLIST_MARKER",
    "ConditionName",
    "DEFAULT_UE_ZONE_BY_SCENE",
    "ENGINE_NOTE_MARKER",
    "EngineName",
    "VALID_CONDITIONS",
    "VALID_ENGINES",
    "extract_prompt_body",
    "prepare_condition_inputs",
    "render_engine_coordinate_note",
    "render_refine_checklist_markdown",
]

ConditionName = Literal["a_text", "b_sketch_png", "c_primitives", "d_engine_sync"]
EngineName = Literal["ue", "godot"]

VALID_CONDITIONS: tuple[ConditionName, ...] = (
    "a_text",
    "b_sketch_png",
    "c_primitives",
    "d_engine_sync",
)
VALID_ENGINES: tuple[EngineName, ...] = ("ue", "godot")

ENGINE_NOTE_MARKER: str = "<!-- GAH_ENGINE_COORDINATE_NOTE -->"
CHECKLIST_MARKER: str = "<!-- GAH_REFINE_CHECKLIST -->"

_UE_COORD_SUMMARY: str = "1 单位 = 1 厘米，X 前、Y 右、Z 上"
_GODOT_COORD_SUMMARY: str = "1 单位 = 1 米，+X 右、+Y 上、-Z 前"

DEFAULT_UE_ZONE_BY_SCENE: dict[str, dict[str, Any]] = {
    "cyber_vault": {
        "prefix": "Vault",
        "origin_cm": (0.0, 0.0, 0.0),
    },
    "tingyu_courtyard": {
        "prefix": "Tingyu",
        "origin_cm": (0.0, 8000.0, 0.0),
    },
}

_PKG_ROOT: Path = Path(__file__).resolve().parents[3]
_REPO_ROOT: Path = Path(__file__).resolve().parents[5]
_PROMPTS_ROOT: Path = _REPO_ROOT / "docs" / "experiments" / "prompts"

_SKETCH_RELATIVE_PATHS: dict[str, tuple[str, ...]] = {
    "cyber_vault": (
        "fixtures",
        "godot_modality",
        "modality_ablation",
        "cond_b_sketch_png",
        "inputs",
        "vault_sketch.png",
    ),
    "tingyu_courtyard": (
        "fixtures",
        "godot_modality",
        "courtyard_ablation",
        "cond_b_sketch_png",
        "inputs",
        "courtyard_sketch.png",
    ),
}

_IR_TO_UE_AXIS: dict[str, str] = {
    "x": "y",
    "y": "z",
    "z": "x",
}


def load_refine_protocol() -> dict[str, Any]:
    """按需调用 `gah_core.protocol.load_refine_protocol`，兼容测试桩动态替换。"""
    import gah_core.protocol as gah_protocol

    return gah_protocol.load_refine_protocol()


def _write_utf8_lf(path: Path, text: str) -> None:
    """以 UTF-8 无 BOM、纯 LF 换行写出文本文件。"""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(normalized.encode("utf-8"))


def _write_deterministic_json(path: Path, payload: Mapping[str, Any]) -> None:
    """以键排序、缩进 2、6 位小数规整、UTF-8 无 BOM 与纯 LF 写出确定性 JSON 文件。"""
    normalized = _normalize_json_value(dict(payload))
    rendered = json.dumps(normalized, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    _write_utf8_lf(path, rendered)


def _strip_source_keys(value: Any) -> Any:
    """递归移除任意嵌套映射中的 `source` 溯源路径字段，避免受试输入材料夹带内部路径。"""
    if isinstance(value, Mapping):
        return {
            str(k): _strip_source_keys(v)
            for k, v in value.items()
            if str(k) != "source"
        }
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        return [_strip_source_keys(item) for item in value]
    return value


def _default_prefix_for_scene(scene_id: str) -> str:
    """解析场景在 UE 侧的默认分区前缀名称。"""
    cfg = DEFAULT_UE_ZONE_BY_SCENE.get(scene_id)
    if cfg is not None:
        return str(cfg["prefix"])
    parts = [part for part in scene_id.replace("-", "_").split("_") if part]
    candidate = "".join(p[:1].upper() + p[1:] for p in parts) or "Scene"
    return _validate_prefix(candidate)


def _resolve_origin_and_prefix(
    spec: SceneSpec,
    *,
    condition: ConditionName,
    engine: EngineName,
    origin_cm: Vec3 | None,
    prefix: str | None,
) -> tuple[Vec3, str]:
    """解析目标分区的 `origin_cm` 与 `prefix`：显式参数优先，否则按场景与条件默认值补全。"""
    resolved_prefix = (
        _validate_prefix(prefix) if prefix is not None else _default_prefix_for_scene(spec.scene_id)
    )
    if origin_cm is not None:
        resolved_origin = _parse_vec3(origin_cm, field_name="origin_cm")
    elif engine == "ue" and condition == "d_engine_sync":
        cfg = DEFAULT_UE_ZONE_BY_SCENE.get(spec.scene_id)
        raw_default = cfg["origin_cm"] if cfg is not None else (0.0, 0.0, 0.0)
        resolved_origin = _parse_vec3(raw_default, field_name="origin_cm")
    else:
        resolved_origin = (0.0, 0.0, 0.0)
    return (
        (_round_float6(resolved_origin[0]), _round_float6(resolved_origin[1]), _round_float6(resolved_origin[2])),
        resolved_prefix,
    )


def _add_vec3(a: Vec3, b: Vec3) -> list[float]:
    """将两个三维向量逐分量相加并规整至 6 位小数。"""
    return [
        _round_float6(a[0] + b[0]),
        _round_float6(a[1] + b[1]),
        _round_float6(a[2] + b[2]),
    ]


def _extract_lock_tolerances(protocol: Mapping[str, Any]) -> dict[str, float]:
    """从协议字典读取五项锁几何容差并规整为浮点字典。"""
    raw = protocol["lock_tolerances"]
    return {
        "locked_pos_m": _round_float6(float(raw["locked_pos_m"])),
        "locked_rot_deg": _round_float6(float(raw["locked_rot_deg"])),
        "locked_extent_m": _round_float6(float(raw["locked_extent_m"])),
        "protected_pos_m": _round_float6(float(raw["protected_pos_m"])),
        "protected_height_rel": _round_float6(float(raw["protected_height_rel"])),
    }


def _lock_tolerances_cm(tol_m: Mapping[str, float]) -> dict[str, float]:
    """将米制锁容差换算为 UE 厘米对照字典。"""
    return {
        "locked_pos_cm": _round_float6(float(tol_m["locked_pos_m"]) * 100.0),
        "locked_rot_deg": _round_float6(float(tol_m["locked_rot_deg"])),
        "locked_extent_cm": _round_float6(float(tol_m["locked_extent_m"]) * 100.0),
        "protected_pos_cm": _round_float6(float(tol_m["protected_pos_m"]) * 100.0),
        "protected_height_rel": _round_float6(float(tol_m["protected_height_rel"])),
    }


def _ue_tags_for_element(elem: ElementSpec, *, prefix: str) -> list[str]:
    """构造与 `ue_builder.py` 完全一致的 5 项标准 UE Actor 标签。"""
    return [
        "UEH_Studio",
        f"UEH_Studio_{prefix}",
        f"UEH_Lock_{elem.lock}",
        f"UEH_Role_{elem.role}",
        f"UEH_Id_{elem.id}",
    ]


def extract_prompt_body(prompt_text: str) -> str:
    """从规范提示词文档或生成后的 `prompt.md` 中剥离末尾引擎坐标与清单追加区块，还原精确正文。"""
    normalized = prompt_text.replace("\r\n", "\n").replace("\r", "\n")
    for marker in (ENGINE_NOTE_MARKER, CHECKLIST_MARKER):
        prefixed = f"\n\n{marker}"
        idx = normalized.find(prefixed)
        if idx != -1:
            return normalized[:idx]
        idx = normalized.find(marker)
        if idx != -1:
            return normalized[:idx].rstrip("\n")
    return normalized


def render_refine_checklist_markdown(protocol: Mapping[str, Any] | None = None) -> str:
    """根据 `load_refine_protocol()` 动态渲染统一的 5 项精修清单与三级锁容差说明。"""
    proto = dict(protocol) if protocol is not None else load_refine_protocol()
    version = int(proto.get("version", 1))
    tol = _extract_lock_tolerances(proto)
    tol_cm = _lock_tolerances_cm(tol)
    checklist = list(proto["checklist"])

    lines: list[str] = [
        f"## 统一 5 项精修清单（`refine_protocol_v{version}`）",
        "",
        "四种输入条件在 UE 与 Godot 双引擎上均采用同一份硬性通过判据与 0 到 20 分细粒度计分规范（总分 100 分；单项仅当全部硬性判据满足时记 `passed = true`）。",
        (
            "三级结构锁容差："
            f"`locked` 位移容差 `<= {tol['locked_pos_m']} m`（`{tol_cm['locked_pos_cm']} cm`）、"
            f"旋转容差 `<= {tol['locked_rot_deg']} deg`、"
            f"包围盒全尺寸变化容差 `<= {tol['locked_extent_m']} m`（`{tol_cm['locked_extent_cm']} cm`）；"
            f"`protected` 水平位置容差 `<= {tol['protected_pos_m']} m`（`{tol_cm['protected_pos_cm']} cm`）、"
            f"相对高度变化容差 `<= {int(round(tol['protected_height_rel'] * 100))}%`（`{tol['protected_height_rel']}`）。"
        ),
        "",
    ]

    for idx, item in enumerate(checklist, 1):
        item_id = str(item["id"])
        title = str(item["title"])
        max_score = int(item.get("max_score", 20))
        hc = item["hard_criteria"]
        summary = str(hc["summary"])
        checks = [str(c) for c in (hc.get("checks") or [])]

        lines.append(f"{idx}. **`{item_id}`**（{title}，满分 {max_score} 分）")
        lines.append(f"   - 核心硬性判据：{summary}")
        for check in checks:
            lines.append(f"   - 验收细则：{check}")
        if hc.get("editable_coverage_rule"):
            lines.append(f"   - 新增 `editable` 图元强制覆盖：{hc['editable_coverage_rule']}")
        if hc.get("hud_exemption_rule"):
            lines.append(f"   - HUD 免检与适用口径：{hc['hud_exemption_rule']}")

    return "\n".join(lines)


def render_engine_coordinate_note(
    engine: EngineName,
    *,
    condition: ConditionName | None = None,
    spec: SceneSpec | None = None,
    origin_cm: Vec3 = (0.0, 0.0, 0.0),
    prefix: str | None = None,
    input_files: Mapping[str, str] | None = None,
) -> str:
    """渲染目标引擎坐标约定、分区标签与本场输入文件说明区块。"""
    if engine not in VALID_ENGINES:
        raise ValueError(f"非法引擎取值：{engine!r}，允许值为 {VALID_ENGINES}")

    resolved_prefix = (
        _validate_prefix(prefix)
        if prefix is not None
        else (_default_prefix_for_scene(spec.scene_id) if spec is not None else "Scene")
    )
    ox, oy, oz = _parse_vec3(origin_cm, field_name="origin_cm")
    origin_fmt = f"({_round_float6(ox)}, {_round_float6(oy)}, {_round_float6(oz)})"

    lines: list[str] = ["## 引擎坐标约定与执行说明", ""]
    if engine == "ue":
        lines.append(f"- **目标引擎**：Unreal Engine 5.8（左手坐标系，**{_UE_COORD_SUMMARY}**）。")
        lines.append(
            "- **跨引擎标准坐标换算关系**：`UE.X = -IR.Z * 100`、`UE.Y = IR.X * 100`、`UE.Z = IR.Y * 100`、`UE.Yaw = -IR.Yaw`；包围盒全尺寸由厘米半尺寸乘 `2` 表示。"
        )
        lines.append(
            f"- **实验分区原点与前缀**：`origin_cm = {origin_fmt}`，`prefix = \"{resolved_prefix}\"`；全部生成或同步的结构与精修 Actor 须带 `UEH_Studio` 与 `UEH_Studio_{resolved_prefix}` 双重标签（白模结构标签规范为 `UEH_Studio`、`UEH_Studio_{resolved_prefix}`、`UEH_Lock_*`、`UEH_Role_*`、`UEH_Id_*`）。"
        )
        lines.append(
            "- **UE 运行红线**：仅通过 `EditorActorSubsystem` 与 `ScopedEditorTransaction` 在内存关卡中操作，严禁调用 `EditorLevelLibrary`，严禁执行任何 `.uasset` 或 `.umap` 落盘保存。"
        )
        if condition == "a_text":
            lines.append(
                "- **跨引擎执行替换说明**：上文保留了历史基准实验的逐字任务描述以确保纯文字语义跨引擎完全等价；在本次 UE 5.8 运行中，请忽略上文历史 Godot 本地目录路径，改在实时 UE 5.8 编辑器的上述分区原点与前缀内完成构建与精修。"
            )
    else:
        lines.append(f"- **目标引擎**：Godot 4.6.1（右手坐标系，**{_GODOT_COORD_SUMMARY}**，与跨引擎 IR 坐标基准一致）。")
        lines.append(
            "- **执行口径**：请在分配给本场运行的独立工程目录内交付静态可编辑的 `.tscn`（`format=3`）与配套脚本，确保 `--headless` 与实机渲染零错误、零警告。"
        )
        if condition == "a_text":
            lines.append(
                "- **跨引擎执行说明**：上文保留了历史基准实验的逐字任务描述以确保语义严格一致；本次运行请以当前分配的独立工作目录及本提示词末尾的统一 5 项精修清单为准。"
            )

    if input_files:
        lines.append("- **本场专属输入文件（位于当前输入目录）**：")
        for key in sorted(input_files.keys()):
            lines.append(f"  - `{key}`：`{input_files[key]}`")

    lines.append(
        "- **盲测隔离纪律**：仅允许读取当前任务目录提供的输入文件与允许的精修工具命令，严禁访问任何外部实验组目录、真值目录或评测基准数据。"
    )
    return "\n".join(lines)


def _render_canonical_dual_engine_note(
    scene_id: str,
    condition: ConditionName,
) -> str:
    """渲染写入 `docs/experiments/prompts/<scene_id>/<condition>.md` 的双引擎通用坐标说明区块。"""
    zone = DEFAULT_UE_ZONE_BY_SCENE.get(scene_id, {"prefix": "Scene", "origin_cm": (0.0, 0.0, 0.0)})
    default_prefix = str(zone["prefix"])
    ox, oy, oz = zone["origin_cm"]
    origin_fmt = f"({float(ox)}, {float(oy)}, {float(oz)})"

    lines: list[str] = [
        "## 引擎坐标约定说明（双引擎通用模板）",
        "",
        f"- **Unreal Engine 5.8（`engine = ue`）**：左手坐标系，**{_UE_COORD_SUMMARY}**；与标准 IR 换算为 `UE.X = -IR.Z * 100`、`UE.Y = IR.X * 100`、`UE.Z = IR.Y * 100`、`UE.Yaw = -IR.Yaw`。默认分区前缀 `{default_prefix}`、默认接力原点 `origin_cm = {origin_fmt}`；白模与精修 Actor 标签规范为 `UEH_Studio`、`UEH_Studio_{default_prefix}`、`UEH_Lock_*`、`UEH_Role_*`、`UEH_Id_*`；严禁使用 `EditorLevelLibrary`，严禁 `.uasset` / `.umap` 落盘。",
        f"- **Godot 4.6.1（`engine = godot`）**：右手坐标系，**{_GODOT_COORD_SUMMARY}**（与标准 IR 坐标完全一致），在当前实验独立工程目录内交付静态可编辑 `.tscn` 与脚本。",
    ]
    if condition == "b_sketch_png":
        lines.append(
            f"- **条件输入文件**：同目录草图文件 `{scene_id}_sketch.png`（UE 与 Godot 共用同一份逐字节完全一致的草图 PNG，网格 1 格 = 1 米 = 100 厘米）。"
        )
    elif condition == "c_primitives":
        lines.append(
            f"- **条件输入文件**：同目录图元文件 `{scene_id}_primitives_<engine>.json`（`godot` 为米制右手坐标，`ue` 已换算为厘米左手坐标并叠加分区原点偏移）。"
        )
    elif condition == "d_engine_sync":
        lines.append(
            f"- **条件输入文件**：同目录锁定接力文件 `{scene_id}_handoff_<engine>.json`（包含按 `locked` / `protected` / `editable` 分组的基线清单、动态容差与不可破坏红线说明）。"
        )
    lines.append(
        "- **单场生成说明**：运行时由 `prepare_condition_inputs` 读取本文件主体并自动将本区块替换为目标引擎的精确执行参数，同时动态同步下方的统一 5 项精修清单。"
    )
    return "\n".join(lines)


def _fallback_prompt_body(spec: SceneSpec, condition: ConditionName) -> str:
    """当输入为未预置基准文档的自定义 `SceneSpec` 时，生成结构化回退提示词主体。"""
    locked_cnt = sum(1 for e in spec.elements if e.lock == "locked")
    protected_cnt = sum(1 for e in spec.elements if e.lock == "protected")
    if condition == "a_text":
        return (
            f"你被分配到跨引擎四路输入模态实验的条件 `(a)` 纯文字描述组，目标场景为「{spec.title}」（场景标识：`{spec.scene_id}`）。\n"
            f"请依据自然语言设计意图从零构建完整可漫游的三维场景，并在完成全部结构与地标布置后执行 5 项精修清单验收。"
        )
    if condition == "b_sketch_png":
        return (
            f"你被分配到跨引擎四路输入模态实验的条件 `(b)` 规范草图 PNG 识图组，目标场景为「{spec.title}」（场景标识：`{spec.scene_id}`）。\n"
            f"请先查看当前输入目录下的草图文件 `{spec.scene_id}_sketch.png`，严格忠实还原草图中的网格比例、外围边界与全部核心地标空间布局，并完成 5 项精修清单。"
        )
    if condition == "c_primitives":
        return (
            f"你被分配到跨引擎四路输入模态实验的条件 `(c)` 结构图元 JSON 组，目标场景为「{spec.title}」（场景标识：`{spec.scene_id}`）。\n"
            f"请严格依据当前输入目录下的结构图元 JSON（共 {len(spec.elements)} 个元素，含 {locked_cnt} 个 `locked` 与 {protected_cnt} 个 `protected`）精确重建全部几何体并完成 5 项精修清单。"
        )
    return (
        f"你被分配到跨引擎四路输入模态实验的条件 `(d)` 引擎原生锁定白模同步与受约束精修组，目标场景为「{spec.title}」（场景标识：`{spec.scene_id}`）。\n"
        f"目标引擎内已预置带三级锁标记的白模（含 {locked_cnt} 个 `locked` 与 {protected_cnt} 个 `protected` 元素）。请严格阅读同目录锁定接力 JSON，确保 `locked` 零几何改动与 `protected` 包络合规，仅在开放自由度内完成 5 项精修清单。"
    )


def _load_prompt_body(spec: SceneSpec, condition: ConditionName) -> str:
    """优先从单一真源 `docs/experiments/prompts/<scene_id>/<condition>.md` 提取主体正文。"""
    canonical_path = _PROMPTS_ROOT / spec.scene_id / f"{condition}.md"
    if canonical_path.is_file():
        raw_doc = canonical_path.read_text(encoding="utf-8")
        return extract_prompt_body(raw_doc)
    return _fallback_prompt_body(spec, condition)


def _convert_single_boolean_to_ue(
    item: Mapping[str, Any],
    *,
    origin_cm: Vec3,
) -> dict[str, Any]:
    """将单条 IR 布尔开洞参数字典换算为 UE 厘米坐标系表达。"""
    out: dict[str, Any] = {}
    for key in ("id", "op", "shape"):
        if key in item:
            out[key] = item[key]
    if item.get("center_m") is not None:
        c_ir = _parse_vec3(item["center_m"], field_name="boolean.center_m")
        out["center_cm"] = _add_vec3(ir_to_ue_point(c_ir), origin_cm)
    if item.get("local_center_m") is not None:
        lc_ir = _parse_vec3(item["local_center_m"], field_name="boolean.local_center_m")
        ux, uy, uz = ir_to_ue_point(lc_ir)
        out["local_center_cm"] = [_round_float6(ux), _round_float6(uy), _round_float6(uz)]
    if item.get("extent_m") is not None:
        e_ir = _parse_vec3(item["extent_m"], field_name="boolean.extent_m")
        ex, ey, ez = ir_to_ue_extent(e_ir)
        out["extent_cm"] = [_round_float6(ex), _round_float6(ey), _round_float6(ez)]
    if item.get("radius_m") is not None:
        out["radius_cm"] = _round_float6(float(item["radius_m"]) * 100.0)
    if item.get("diameter_m") is not None:
        out["diameter_cm"] = _round_float6(float(item["diameter_m"]) * 100.0)
    if item.get("depth_m") is not None:
        out["depth_cm"] = _round_float6(float(item["depth_m"]) * 100.0)
    if item.get("height_m") is not None:
        out["height_cm"] = _round_float6(float(item["height_m"]) * 100.0)
    if item.get("axis") is not None:
        axis_ir = str(item["axis"]).strip().lower()
        out["axis_ir"] = axis_ir
        out["axis_ue"] = _IR_TO_UE_AXIS.get(axis_ir, axis_ir)
    if item.get("yaw_deg") is not None:
        out["yaw_deg"] = _round_float6(ir_to_ue_yaw_deg(float(item["yaw_deg"])))
    return out


def _extract_boolean_ue(
    params: Mapping[str, Any],
    *,
    origin_cm: Vec3,
) -> list[dict[str, Any]]:
    """提取元素 `params` 中直接或邻接隔墙附带的布尔开洞列表并换算至 UE 厘米坐标系。"""
    results: list[dict[str, Any]] = []
    direct = params.get("boolean")
    if isinstance(direct, Mapping):
        results.append(_convert_single_boolean_to_ue(direct, origin_cm=origin_cm))
    elif isinstance(direct, Sequence) and not isinstance(direct, (str, bytes)):
        for item in direct:
            if isinstance(item, Mapping):
                results.append(_convert_single_boolean_to_ue(item, origin_cm=origin_cm))

    adjoining = params.get("adjoining_moon_gate_wall")
    if isinstance(adjoining, Mapping):
        host_ue: dict[str, Any] = {}
        if adjoining.get("center_m") is not None:
            host_ue["center_cm"] = _add_vec3(
                ir_to_ue_point(_parse_vec3(adjoining["center_m"], field_name="adjoining.center_m")),
                origin_cm,
            )
        if adjoining.get("extent_m") is not None:
            ex, ey, ez = ir_to_ue_extent(
                _parse_vec3(adjoining["extent_m"], field_name="adjoining.extent_m")
            )
            host_ue["extent_cm"] = [_round_float6(ex), _round_float6(ey), _round_float6(ez)]
        raw_adj_bool = adjoining.get("boolean")
        if isinstance(raw_adj_bool, Sequence) and not isinstance(raw_adj_bool, (str, bytes)):
            for item in raw_adj_bool:
                if isinstance(item, Mapping):
                    converted = _convert_single_boolean_to_ue(item, origin_cm=origin_cm)
                    if host_ue:
                        converted["host_wall_ue"] = dict(host_ue)
                    results.append(converted)
    return results


def _convert_zone_for_engine(
    zone: Mapping[str, Any],
    *,
    engine: EngineName,
    origin_cm: Vec3,
) -> dict[str, Any]:
    """将 `SceneSpec.zones` 单条语义分区记录转换为目标引擎坐标系字典。"""
    clean_zone = _strip_source_keys(dict(zone))
    if engine == "godot":
        return dict(clean_zone)

    out: dict[str, Any] = {}
    for key, val in clean_zone.items():
        if key == "center_m":
            out["center_cm"] = _add_vec3(
                ir_to_ue_point(_parse_vec3(val, field_name="zone.center_m")),
                origin_cm,
            )
        elif key == "position_m":
            out["location_cm"] = _add_vec3(
                ir_to_ue_point(_parse_vec3(val, field_name="zone.position_m")),
                origin_cm,
            )
        elif key == "look_at_m":
            out["look_at_cm"] = _add_vec3(
                ir_to_ue_point(_parse_vec3(val, field_name="zone.look_at_m")),
                origin_cm,
            )
        elif key == "eye_pos_m":
            out["eye_location_cm"] = _add_vec3(
                ir_to_ue_point(_parse_vec3(val, field_name="zone.eye_pos_m")),
                origin_cm,
            )
        elif key == "eye_y_m":
            out["eye_height_cm"] = _round_float6(float(val) * 100.0)
        elif key == "extent_m":
            ex, ey, ez = ir_to_ue_extent(_parse_vec3(val, field_name="zone.extent_m"))
            out["extent_cm"] = [_round_float6(ex), _round_float6(ey), _round_float6(ez)]
        elif key == "room_size_m":
            ex, ey, ez = ir_to_ue_extent(_parse_vec3(val, field_name="zone.room_size_m"))
            out["room_size_cm"] = [_round_float6(ex), _round_float6(ey), _round_float6(ez)]
        elif key == "boolean" and isinstance(val, Sequence) and not isinstance(val, (str, bytes)):
            out["boolean_ue"] = [
                _convert_single_boolean_to_ue(item, origin_cm=origin_cm)
                for item in val
                if isinstance(item, Mapping)
            ]
        else:
            out[key] = val
    return out


def _convert_ray_check_for_engine(
    ray: RayCheck,
    *,
    engine: EngineName,
    origin_cm: Vec3,
) -> dict[str, Any]:
    """将物理射线核验规格转换为目标引擎坐标字典。"""
    if engine == "godot":
        return {
            "name": ray.name,
            "start_m": list(ray.start_m),
            "end_m": list(ray.end_m),
            "expect_hit": bool(ray.expect_hit),
            "target_id": ray.target_id,
        }
    return {
        "name": ray.name,
        "start_cm": _add_vec3(ir_to_ue_point(ray.start_m), origin_cm),
        "end_cm": _add_vec3(ir_to_ue_point(ray.end_m), origin_cm),
        "expect_hit": bool(ray.expect_hit),
        "target_id": ray.target_id,
    }


def _coordinate_system_metadata(engine: EngineName, *, origin_cm: Vec3) -> dict[str, Any]:
    """构建 JSON 输出中的坐标系元数据块。"""
    if engine == "ue":
        return {
            "axes": "+X 前、+Y 右、+Z 上",
            "handedness": "left_handed",
            "origin_cm": [
                _round_float6(origin_cm[0]),
                _round_float6(origin_cm[1]),
                _round_float6(origin_cm[2]),
            ],
            "summary": _UE_COORD_SUMMARY,
            "unit": "cm",
        }
    return {
        "axes": "+X 右、+Y 上、-Z 前",
        "handedness": "right_handed",
        "summary": _GODOT_COORD_SUMMARY,
        "unit": "m",
    }


def _checklist_json_summary(protocol: Mapping[str, Any]) -> list[dict[str, Any]]:
    """提取协议 5 项清单的紧凑机器可读摘要。"""
    return [
        {
            "id": str(item["id"]),
            "title": str(item["title"]),
            "max_score": int(item.get("max_score", 20)),
            "hard_criteria": dict(item["hard_criteria"]),
        }
        for item in protocol["checklist"]
    ]


def _build_element_entry(
    elem: ElementSpec,
    *,
    engine: EngineName,
    origin_cm: Vec3,
    prefix: str,
    tol_m: Mapping[str, float],
    tol_cm: Mapping[str, float],
    include_tolerances: bool = False,
) -> dict[str, Any]:
    """将单个 `ElementSpec` 序列化为目标引擎坐标下的结构图元或锁定基线记录。"""
    clean_params = _strip_source_keys(dict(elem.params))
    base: dict[str, Any] = {
        "id": elem.id,
        "role": elem.role,
        "kind": elem.kind,
        "lock": elem.lock,
        "params": clean_params,
    }

    if engine == "godot":
        base["position_m"] = list(elem.position_m)
        base["extent_m"] = list(elem.extent_m)
        base["yaw_deg"] = _round_float6(elem.yaw_deg)
    else:
        ux, uy, uz = ir_to_ue_point(elem.position_m)
        ex, ey, ez = ir_to_ue_extent(elem.extent_m)
        base["location_cm"] = _add_vec3((ux, uy, uz), origin_cm)
        base["extent_cm"] = [_round_float6(ex), _round_float6(ey), _round_float6(ez)]
        base["yaw_deg"] = _round_float6(ir_to_ue_yaw_deg(elem.yaw_deg))
        base["ue_label"] = f"UEH_{prefix}_{elem.id}"
        base["ue_tags"] = _ue_tags_for_element(elem, prefix=prefix)
        boolean_ue = _extract_boolean_ue(clean_params, origin_cm=origin_cm)
        if boolean_ue:
            base["boolean_ue"] = boolean_ue

    if include_tolerances:
        if elem.lock == "locked":
            entry_tol: dict[str, Any] = {
                "pos_m": tol_m["locked_pos_m"],
                "rot_deg": tol_m["locked_rot_deg"],
                "extent_m": tol_m["locked_extent_m"],
            }
            if engine == "ue":
                entry_tol["pos_cm"] = tol_cm["locked_pos_cm"]
                entry_tol["extent_cm"] = tol_cm["locked_extent_cm"]
            base["tolerances"] = entry_tol
        elif elem.lock == "protected":
            entry_tol = {
                "pos_m": tol_m["protected_pos_m"],
                "height_rel": tol_m["protected_height_rel"],
            }
            if engine == "ue":
                entry_tol["pos_cm"] = tol_cm["protected_pos_cm"]
            base["tolerances"] = entry_tol
        else:
            base["tolerances"] = {
                "editable_rule": "允许自由调整或新增，但必须通过 collision_navigation 与 gameplay_sightlines_hud 全覆盖检查。",
            }

    return base


def _build_primitives_payload(
    spec: SceneSpec,
    *,
    engine: EngineName,
    origin_cm: Vec3,
    prefix: str,
    protocol: Mapping[str, Any],
) -> dict[str, Any]:
    """构造条件 `c_primitives` 的结构图元 JSON 载荷。"""
    tol_m = _extract_lock_tolerances(protocol)
    tol_cm = _lock_tolerances_cm(tol_m)
    elements = [
        _build_element_entry(
            el,
            engine=engine,
            origin_cm=origin_cm,
            prefix=prefix,
            tol_m=tol_m,
            tol_cm=tol_cm,
            include_tolerances=False,
        )
        for el in spec.elements
    ]
    payload: dict[str, Any] = {
        "schema": "gah_condition_primitives_v1",
        "condition": "c_primitives",
        "engine": engine,
        "scene_id": spec.scene_id,
        "title": spec.title,
        "protocol_version": int(protocol.get("version", 1)),
        "coordinate_system": _coordinate_system_metadata(engine, origin_cm=origin_cm),
        "lock_tolerances": tol_m,
        "landmark_ids": list(spec.landmark_ids),
        "elements": elements,
        "zones": [
            _convert_zone_for_engine(z, engine=engine, origin_cm=origin_cm) for z in spec.zones
        ],
        "ray_checks": [
            _convert_ray_check_for_engine(r, engine=engine, origin_cm=origin_cm)
            for r in spec.ray_checks
        ],
        "checklist": _checklist_json_summary(protocol),
    }
    if engine == "ue":
        payload["lock_tolerances_cm"] = tol_cm
        payload["ue_zone"] = {
            "prefix": prefix,
            "origin_cm": [
                _round_float6(origin_cm[0]),
                _round_float6(origin_cm[1]),
                _round_float6(origin_cm[2]),
            ],
            "actor_label_pattern": f"UEH_{prefix}_<id>",
            "tag_conventions": [
                "UEH_Studio",
                f"UEH_Studio_{prefix}",
                "UEH_Lock_*",
                "UEH_Role_*",
                "UEH_Id_*",
            ],
        }
    return payload


def _build_handoff_payload(
    spec: SceneSpec,
    *,
    engine: EngineName,
    origin_cm: Vec3,
    prefix: str,
    protocol: Mapping[str, Any],
) -> dict[str, Any]:
    """构造条件 `d_engine_sync` 的锁定接力上下文 JSON 载荷。"""
    tol_m = _extract_lock_tolerances(protocol)
    tol_cm = _lock_tolerances_cm(tol_m)
    groups: dict[str, list[dict[str, Any]]] = {
        "locked": [],
        "protected": [],
        "editable": [],
    }
    for el in spec.elements:
        entry = _build_element_entry(
            el,
            engine=engine,
            origin_cm=origin_cm,
            prefix=prefix,
            tol_m=tol_m,
            tol_cm=tol_cm,
            include_tolerances=True,
        )
        groups[el.lock].append(entry)

    locked_baseline = [*groups["locked"], *groups["protected"]]
    invariants = {
        "locked_rule": (
            f"所有 `locked` 图元（共 {len(groups['locked'])} 项）严禁移动、旋转、缩放、重命名或删除，"
            f"位移容差 <= {tol_m['locked_pos_m']} m（{tol_cm['locked_pos_cm']} cm）、"
            f"旋转容差 <= {tol_m['locked_rot_deg']} deg、"
            f"全尺寸变化容差 <= {tol_m['locked_extent_m']} m（{tol_cm['locked_extent_cm']} cm），"
            "仅允许升级表面材质与挂载不改变主体包围盒的外部视觉装饰（locked_mutation_rate_pct 必须为 0.0）。"
        ),
        "protected_rule": (
            f"所有 `protected` 图元（共 {len(groups['protected'])} 项）严禁直接删除，"
            f"允许在水平位置容差 <= {tol_m['protected_pos_m']} m（{tol_cm['protected_pos_cm']} cm）"
            f"与相对高度变化容差 <= {int(round(tol_m['protected_height_rel'] * 100))}% 内微调，"
            "或按隐藏锚点代理机制原地替换为真实美术资产与细化组合体（protected_preserved_rate_pct 须保持 100.0）。"
        ),
        "editable_rule": (
            "所有 `editable` 开放区域允许自由新增灯光、氛围与贴地道具细节，"
            "但全部新增与改动的 `editable` 图元必须完整纳入第 4 项 `collision_navigation` "
            "与第 5 项 `gameplay_sightlines_hud` 的物理碰撞、门洞通畅与主视线兜底检测。"
        ),
    }

    payload: dict[str, Any] = {
        "schema": "gah_condition_handoff_v1",
        "condition": "d_engine_sync",
        "engine": engine,
        "scene_id": spec.scene_id,
        "title": spec.title,
        "protocol_version": int(protocol.get("version", 1)),
        "coordinate_system": _coordinate_system_metadata(engine, origin_cm=origin_cm),
        "lock_tolerances": tol_m,
        "invariants": invariants,
        "counts": {
            "total": len(spec.elements),
            "locked": len(groups["locked"]),
            "protected": len(groups["protected"]),
            "editable": len(groups["editable"]),
        },
        "groups": groups,
        "locked_baseline": locked_baseline,
        "landmark_ids": list(spec.landmark_ids),
        "zones": [
            _convert_zone_for_engine(z, engine=engine, origin_cm=origin_cm) for z in spec.zones
        ],
        "ray_checks": [
            _convert_ray_check_for_engine(r, engine=engine, origin_cm=origin_cm)
            for r in spec.ray_checks
        ],
        "checklist": _checklist_json_summary(protocol),
    }

    if engine == "ue":
        payload["lock_tolerances_cm"] = tol_cm
        payload["ue_graybox"] = {
            "prefix": prefix,
            "origin_cm": [
                _round_float6(origin_cm[0]),
                _round_float6(origin_cm[1]),
                _round_float6(origin_cm[2]),
            ],
            "actor_label_pattern": f"UEH_{prefix}_<id>",
            "required_tags": {
                "studio": "UEH_Studio",
                "zone": f"UEH_Studio_{prefix}",
                "lock_prefix": "UEH_Lock_",
                "role_prefix": "UEH_Role_",
                "id_prefix": "UEH_Id_",
            },
            "tag_conventions": [
                "UEH_Studio",
                f"UEH_Studio_{prefix}",
                "UEH_Lock_*",
                "UEH_Role_*",
                "UEH_Id_*",
            ],
        }
    else:
        payload["godot_graybox"] = {
            "lock_metadata_key": "metadata/harness_lock",
            "role_metadata_key": "metadata/harness_role",
            "id_metadata_key": "metadata/harness_id",
        }
    return payload


def _resolve_sketch_source(scene_id: str) -> Path:
    """定位指定场景对应的规范人类俯视草图 PNG 源文件（跨引擎共用）。"""
    rel_parts = _SKETCH_RELATIVE_PATHS.get(scene_id)
    if rel_parts is None:
        raise FileNotFoundError(f"未注册场景 {scene_id!r} 的规范草图 PNG 来源。")
    source = _PKG_ROOT.joinpath(*rel_parts)
    if not source.is_file():
        raise FileNotFoundError(f"未找到场景 {scene_id!r} 的草图 PNG 文件。")
    return source


def prepare_condition_inputs(
    spec: SceneSpec,
    *,
    condition: ConditionName,
    engine: EngineName,
    out_dir: Path,
    origin_cm: Vec3 | None = None,
    prefix: str | None = None,
) -> dict[str, Path]:
    """为单场跨引擎输入模态实验生成完整输入材料并返回输出文件映射。

    参数：
    - `spec`：引擎无关场景规格 `SceneSpec`。
    - `condition`：四种输入条件之一（`a_text` / `b_sketch_png` / `c_primitives` / `d_engine_sync`）。
    - `engine`：目标引擎（`ue` / `godot`）。
    - `out_dir`：输出目录（不存在时自动创建）。
    - `origin_cm`：UE 分区原点偏移（厘米）。未显式传入时，`c_primitives` 默认 `(0.0, 0.0, 0.0)`
      以保证元素坐标严格等于 `ir_to_ue_point(el.position_m)`；`d_engine_sync` 在 UE 侧默认采用
      场景标准分区原点（`cyber_vault` 为 `(0.0, 0.0, 0.0)`，`tingyu_courtyard` 为 `(0.0, 8000.0, 0.0)`）。
    - `prefix`：UE 实验分区前缀（未传入时 `cyber_vault` 默认 `"Vault"`，`tingyu_courtyard` 默认 `"Tingyu"`）。
    """
    if not isinstance(spec, SceneSpec):
        raise TypeError(f"spec 必须为 SceneSpec 实例，收到：{type(spec).__name__}")
    if condition not in VALID_CONDITIONS:
        raise ValueError(f"非法条件取值：{condition!r}，允许值为 {VALID_CONDITIONS}")
    if engine not in VALID_ENGINES:
        raise ValueError(f"非法引擎取值：{engine!r}，允许值为 {VALID_ENGINES}")

    resolved_origin, resolved_prefix = _resolve_origin_and_prefix(
        spec,
        condition=condition,
        engine=engine,
        origin_cm=origin_cm,
        prefix=prefix,
    )

    target_dir = Path(out_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    protocol = load_refine_protocol()

    outputs: dict[str, Path] = {}
    prompt_input_files: dict[str, str] = {}

    if condition == "b_sketch_png":
        sketch_src = _resolve_sketch_source(spec.scene_id)
        sketch_dst = target_dir / f"{spec.scene_id}_sketch.png"
        sketch_dst.write_bytes(sketch_src.read_bytes())
        outputs["sketch"] = sketch_dst
        prompt_input_files["sketch"] = sketch_dst.name
    elif condition == "c_primitives":
        prim_dst = target_dir / f"{spec.scene_id}_primitives_{engine}.json"
        prim_payload = _build_primitives_payload(
            spec,
            engine=engine,
            origin_cm=resolved_origin,
            prefix=resolved_prefix,
            protocol=protocol,
        )
        _write_deterministic_json(prim_dst, prim_payload)
        outputs["primitives"] = prim_dst
        prompt_input_files["primitives"] = prim_dst.name
    elif condition == "d_engine_sync":
        handoff_dst = target_dir / f"{spec.scene_id}_handoff_{engine}.json"
        handoff_payload = _build_handoff_payload(
            spec,
            engine=engine,
            origin_cm=resolved_origin,
            prefix=resolved_prefix,
            protocol=protocol,
        )
        _write_deterministic_json(handoff_dst, handoff_payload)
        outputs["handoff"] = handoff_dst
        prompt_input_files["handoff"] = handoff_dst.name

    body = _load_prompt_body(spec, condition)
    engine_note = render_engine_coordinate_note(
        engine,
        condition=condition,
        spec=spec,
        origin_cm=resolved_origin,
        prefix=resolved_prefix,
        input_files=prompt_input_files or None,
    )
    checklist_md = render_refine_checklist_markdown(protocol)
    rendered_prompt = (
        f"{body}\n\n"
        f"{ENGINE_NOTE_MARKER}\n"
        f"{engine_note}\n\n"
        f"{CHECKLIST_MARKER}\n"
        f"{checklist_md}\n"
    )
    prompt_dst = target_dir / "prompt.md"
    _write_utf8_lf(prompt_dst, rendered_prompt)
    outputs["prompt"] = prompt_dst

    return outputs
