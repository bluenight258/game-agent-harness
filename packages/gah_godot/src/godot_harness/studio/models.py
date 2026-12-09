"""创作工坊（Prompt & Sketch Studio）v2 双模数据模型与严格边界校验。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import copy
from dataclasses import dataclass, field
import math
import re
from typing import Any, Literal
import unicodedata


class StudioValidationError(ValueError):
    """创作工坊参数校验、几何规范、同步模式或锁保护异常。"""

    def __init__(
        self,
        message: str,
        *,
        code: str = "INVALID_STUDIO_INPUT",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = str(code)
        self.details: dict[str, Any] = dict(details or {})


STUDIO_LIMITS: dict[str, int] = {
    "max_nodes": 240,
    "max_primitives": 160,
    "max_strokes": 60,
    "max_stroke_summary_pts": 24,
    "max_zones": 24,
    "max_labels": 32,
    "max_floors": 8,
    "max_openings": 32,
    "max_sketches": 60,
    "max_presets": 100,
    "max_png_bytes": 4 * 1024 * 1024,
    "max_orbit_gif_bytes": 8 * 1024 * 1024,
}

VALID_SKETCH_MODES: tuple[str, ...] = ("topdown_xy", "elevation_xz", "scene_2d")
VALID_LOCKS: tuple[str, ...] = ("editable", "protected", "locked")
VALID_GRID_UNITS: tuple[int, ...] = (16, 32, 50, 64, 100, 128, 200)
VALID_STAIR_STYLES: tuple[str, ...] = ("straight", "spiral")
VALID_OPEN_SIDES: tuple[str, ...] = ("none", "south", "north", "east", "west")
VALID_DOOR_STYLES: tuple[str, ...] = ("rect", "arch")
VALID_PILLAR_SHAPES: tuple[str, ...] = ("cylinder", "cube")
VALID_PROP_SHAPES_3D: tuple[str, ...] = ("box", "cylinder", "sphere", "capsule")
VALID_PROP_SHAPES_2D: tuple[str, ...] = ("rect", "circle", "polygon", "sprite")
VALID_LIGHT_TYPES_3D: tuple[str, ...] = ("omni", "spot", "directional")

PRIMITIVE_KINDS_3D: tuple[str, ...] = (
    "wall",
    "floor",
    "roof",
    "stair",
    "arch",
    "prop",
    "light",
    "player_start",
    "target",
    "stroke",
    # 兼容扩展图元类型
    "door",
    "window",
    "pillar",
    "cover",
    "opening",
    "spawn",
    "custom",
)

PRIMITIVE_KINDS_2D: tuple[str, ...] = (
    "platform_2d",
    "wall_2d",
    "tile_region_2d",
    "hazard_2d",
    "light_2d",
    "spawn_2d",
    "target_2d",
    "prop_2d",
    "stroke_2d",
)

_PREFIX_RE = re.compile(r"^[A-Za-z0-9_]{1,24}$")
_FLOOR_ID_RE = re.compile(r"^[A-Za-z0-9_]{1,16}$")
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_HEX_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")


@dataclass
class FloorSpec:
    """3D 多楼层定义。"""

    id: str
    name: str
    elevation_cm: float = 0.0
    height_cm: float = 360.0
    visible: bool = True
    has_slab: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "elevation_cm": self.elevation_cm,
            "height_cm": self.height_cm,
            "visible": self.visible,
            "has_slab": self.has_slab,
        }


@dataclass
class SketchDocument:
    """Sketch v2 标准化草图文档（支持 3D 与 2D 双模）。"""

    id: str = "sketch_draft"
    title: str = "未命名草图"
    version: int = 2
    mode: Literal["topdown_xy", "elevation_xz", "scene_2d"] = "topdown_xy"
    grid_cm: int = 100
    world_width_cm: float = 2400.0
    world_depth_cm: float = 1800.0
    origin_cm: list[float] = field(default_factory=lambda: [0.0, 0.0, 0.0])
    origin_2d: list[float] = field(default_factory=lambda: [0.0, 0.0])
    active_floor_id: str = "F1"
    auto_stack_floors: bool = True
    floors: list[dict[str, Any]] = field(default_factory=list)
    openings: list[dict[str, Any]] = field(default_factory=list)
    primitives: list[dict[str, Any]] = field(default_factory=list)
    strokes: list[dict[str, Any]] = field(default_factory=list)
    zones: list[dict[str, Any]] = field(default_factory=list)
    labels: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "version": self.version,
            "mode": self.mode,
            "grid_cm": self.grid_cm,
            "world_width_cm": self.world_width_cm,
            "world_depth_cm": self.world_depth_cm,
            "origin_cm": list(self.origin_cm),
            "origin_2d": list(self.origin_2d),
            "active_floor_id": self.active_floor_id,
            "auto_stack_floors": self.auto_stack_floors,
            "floors": copy.deepcopy(self.floors),
            "openings": copy.deepcopy(self.openings),
            "primitives": copy.deepcopy(self.primitives),
            "strokes": copy.deepcopy(self.strokes),
            "zones": copy.deepcopy(self.zones),
            "labels": copy.deepcopy(self.labels),
        }


def _has_forbidden_chars(text: str, *, allow_whitespace_controls: bool = False) -> bool:
    for ch in text:
        cat = unicodedata.category(ch)
        if cat in {"Cf", "Zl", "Zp"}:
            return True
        if cat == "Cc":
            if allow_whitespace_controls and ch in ("\n", "\r", "\t"):
                continue
            return True
    return False


def clean_single_line_text(raw: Any, *, field_name: str, max_len: int = 240) -> str:
    """清洗单行文本，拒绝不可见控制/格式字符并防 Markdown 删除线误触。"""
    if raw is None:
        return ""
    text = str(raw)
    if _has_forbidden_chars(text, allow_whitespace_controls=True):
        # 剥离不可见控制/格式字符，对显式路径或 ID 另行严格校验
        text = "".join(
            " " if ch in ("\n", "\r", "\t") else ch
            for ch in text
            if unicodedata.category(ch) not in {"Cc", "Cf", "Zl", "Zp"} or ch in ("\n", "\r", "\t")
        )
    result = text.strip()
    if len(result) > max_len:
        result = result[:max_len]
    return result.replace("~", "～")


def require_safe_id(raw_id: Any, *, field_name: str = "id") -> str:
    """校验标识符不含路径穿越、NUL 字节或不可见格式字符。"""
    if not isinstance(raw_id, str):
        raise StudioValidationError(
            f"字段 '{field_name}' 必须为字符串：{raw_id!r}",
            code="INVALID_ID",
            details={"field": field_name},
        )
    if _has_forbidden_chars(raw_id) or "/" in raw_id or "\\" in raw_id or ".." in raw_id:
        raise StudioValidationError(
            f"标识符 '{field_name}' 含有非法字符或路径穿越片段：{raw_id!r}",
            code="INVALID_PATH",
            details={"field": field_name},
        )
    clean = raw_id.strip()
    if not _SAFE_ID_RE.fullmatch(clean):
        raise StudioValidationError(
            f"标识符 '{field_name}' 格式非法（仅允许字母/数字/_/-，长度 1–64）：{raw_id!r}",
            code="INVALID_ID",
            details={"field": field_name},
        )
    return clean


def validate_prefix(prefix: Any) -> str:
    """校验幂等节点前缀。"""
    if not isinstance(prefix, str) or _has_forbidden_chars(prefix) or not _PREFIX_RE.fullmatch(prefix):
        raise StudioValidationError(
            "prefix 仅允许 1 至 24 位字母、数字与下划线（^[A-Za-z0-9_]{1,24}$）。",
            code="INVALID_PREFIX",
            details={"prefix": repr(prefix)},
        )
    return prefix


def require_finite_float(
    val: Any,
    name: str,
    *,
    min_val: float | None = None,
    max_val: float | None = None,
    gt_val: float | None = None,
) -> float:
    """严格校验有限浮点数（拒绝 bool、NaN、Inf 与越界）。"""
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise StudioValidationError(
            f"字段 '{name}' 必须为有限数值，不能为布尔或非数值：{val!r}",
            code="INVALID_NUMBER",
            details={"field": name, "value": repr(val)},
        )
    try:
        fval = float(val)
    except OverflowError as exc:
        raise StudioValidationError(
            f"字段 '{name}' 数值溢出：{val!r}",
            code="INVALID_NUMBER",
            details={"field": name},
        ) from exc
    if not math.isfinite(fval):
        raise StudioValidationError(
            f"字段 '{name}' 不允许 NaN 或 Inf：{val!r}",
            code="INVALID_NUMBER",
            details={"field": name},
        )
    if gt_val is not None and not (fval > gt_val):
        raise StudioValidationError(
            f"字段 '{name}' 必须严格大于 {gt_val}，当前为 {fval}",
            code="OUT_OF_RANGE",
            details={"field": name, "value": fval},
        )
    if min_val is not None and fval < min_val:
        raise StudioValidationError(
            f"字段 '{name}' 不能小于 {min_val}，当前为 {fval}",
            code="OUT_OF_RANGE",
            details={"field": name, "value": fval},
        )
    if max_val is not None and fval > max_val:
        raise StudioValidationError(
            f"字段 '{name}' 不能大于 {max_val}，当前为 {fval}",
            code="OUT_OF_RANGE",
            details={"field": name, "value": fval},
        )
    return fval


def require_int(
    val: Any,
    name: str,
    *,
    min_val: int | None = None,
    max_val: int | None = None,
) -> int:
    """严格校验非布尔整数。"""
    if isinstance(val, bool) or not isinstance(val, int):
        raise StudioValidationError(
            f"字段 '{name}' 必须为非布尔整数：{val!r}",
            code="INVALID_INTEGER",
            details={"field": name, "value": repr(val)},
        )
    if min_val is not None and val < min_val:
        raise StudioValidationError(
            f"字段 '{name}' 不能小于 {min_val}，当前为 {val}",
            code="OUT_OF_RANGE",
            details={"field": name, "value": val},
        )
    if max_val is not None and val > max_val:
        raise StudioValidationError(
            f"字段 '{name}' 不能大于 {max_val}，当前为 {val}",
            code="OUT_OF_RANGE",
            details={"field": name, "value": val},
        )
    return int(val)


def require_bool(val: Any, name: str) -> bool:
    if not isinstance(val, bool):
        raise StudioValidationError(
            f"字段 '{name}' 必须为布尔值：{val!r}",
            code="INVALID_BOOLEAN",
            details={"field": name},
        )
    return val


def require_hex_color(val: Any, name: str, *, default: str | None = None) -> str:
    if val is None and default is not None:
        return default
    if not isinstance(val, str) or not _HEX_COLOR_RE.fullmatch(val.strip()):
        raise StudioValidationError(
            f"字段 '{name}' 必须为 #RRGGBB 十六进制颜色：{val!r}",
            code="INVALID_COLOR",
            details={"field": name},
        )
    return val.strip().lower()


def hex_to_rgb01(color_hex: str) -> tuple[float, float, float]:
    clean = require_hex_color(color_hex, "color_hex")
    return (
        round(int(clean[1:3], 16) / 255.0, 4),
        round(int(clean[3:5], 16) / 255.0, 4),
        round(int(clean[5:7], 16) / 255.0, 4),
    )


def require_lock(val: Any, field_name: str = "lock") -> str:
    if val is None or val == "":
        return "editable"
    if not isinstance(val, str):
        raise StudioValidationError(
            f"字段 '{field_name}' 必须为字符串：{val!r}",
            code="INVALID_LOCK",
            details={"field": field_name},
        )
    norm = val.strip().lower()
    if norm not in VALID_LOCKS:
        raise StudioValidationError(
            f"字段 '{field_name}' 仅支持 {VALID_LOCKS}，收到 {val!r}",
            code="INVALID_LOCK",
            details={"field": field_name, "value": val},
        )
    return norm


def _normalize_opening_dict(
    item: Mapping[str, Any],
    *,
    field_label: str,
    pid: str,
    pfid: str,
    plock: str,
    ptag: str,
) -> dict[str, Any]:
    open_side = str(item.get("open_side") or "none").strip().lower()
    if open_side not in VALID_OPEN_SIDES:
        raise StudioValidationError(
            f"{field_label}.open_side '{open_side}' 仅支持 {VALID_OPEN_SIDES}。",
            code="INVALID_PRIMITIVE",
        )
    return {
        "id": pid,
        "kind": "opening",
        "floor_id": pfid,
        "lock": plock,
        "x": require_finite_float(item.get("x", 0.0), f"{field_label}.x"),
        "y": require_finite_float(item.get("y", 0.0), f"{field_label}.y"),
        "width_cm": require_finite_float(
            item.get("width_cm", 220.0), f"{field_label}.width_cm", min_val=40.0, max_val=10000.0
        ),
        "depth_cm": require_finite_float(
            item.get("depth_cm", 260.0), f"{field_label}.depth_cm", min_val=40.0, max_val=10000.0
        ),
        "angle_deg": require_finite_float(item.get("angle_deg", 0.0), f"{field_label}.angle_deg"),
        "has_railing": require_bool(item.get("has_railing", True), f"{field_label}.has_railing"),
        "open_side": open_side,
        "railing_height_cm": require_finite_float(
            item.get("railing_height_cm", 95.0),
            f"{field_label}.railing_height_cm",
            min_val=20.0,
            max_val=300.0,
        ),
        "tag": ptag,
    }


def _normalize_stroke_dict(
    stroke: Mapping[str, Any],
    *,
    field_label: str,
    sid: str,
    sfid: str,
    slock: str,
    warnings: list[str],
    is_2d: bool = False,
) -> dict[str, Any] | None:
    role = clean_single_line_text(stroke.get("role") or "silhouette", field_name="role", max_len=32) or "silhouette"
    color_hex = require_hex_color(stroke.get("color_hex"), f"{field_label}.color_hex", default="#22d3ee")
    width_px = require_finite_float(
        stroke.get("width_px", 4.0), f"{field_label}.width_px", gt_val=0.0, max_val=128.0
    )
    raw_pts = stroke.get("points", [])
    if not isinstance(raw_pts, (list, tuple)):
        raise StudioValidationError(f"{field_label}.points 必须为点集列表。", code="INVALID_STROKE")
    pts: list[list[float]] = []
    for pidx, pt in enumerate(raw_pts):
        if not isinstance(pt, (list, tuple)) or len(pt) != 2:
            raise StudioValidationError(
                f"{field_label}.points[{pidx}] 必须为二元坐标 [x, y]。",
                code="INVALID_STROKE",
            )
        pts.append(
            [
                require_finite_float(pt[0], f"{field_label}.points[{pidx}][0]"),
                require_finite_float(pt[1], f"{field_label}.points[{pidx}][1]"),
            ]
        )
    if not pts:
        warnings.append(f"已跳过空点集自由笔划 '{sid}'。")
        return None
    rec: dict[str, Any] = {
        "id": sid,
        "floor_id": sfid,
        "lock": slock,
        "role": role,
        "color_hex": color_hex,
        "width_px": width_px,
        "points": pts,
    }
    if is_2d:
        rec["kind"] = "stroke_2d"
        rec["collision"] = require_bool(stroke.get("collision", True), f"{field_label}.collision")
    else:
        if stroke.get("wall_thickness_cm") is not None:
            rec["wall_thickness_cm"] = require_finite_float(
                stroke.get("wall_thickness_cm"),
                f"{field_label}.wall_thickness_cm",
                min_val=10.0,
                max_val=200.0,
            )
        if stroke.get("wall_height_cm") is not None:
            rec["wall_height_cm"] = require_finite_float(
                stroke.get("wall_height_cm"),
                f"{field_label}.wall_height_cm",
                min_val=60.0,
                max_val=2000.0,
            )
    return rec


def normalize_sketch_document(
    raw: Any,
    *,
    default_wall_height_cm: float = 360.0,
    default_wall_thickness_cm: float = 30.0,
    default_door_height_cm: float = 260.0,
) -> tuple[dict[str, Any], list[str]]:
    """校验并归一化 Sketch v2 文档（同时支持 3D `topdown_xy`/`elevation_xz` 与 2D `scene_2d`）。"""
    if isinstance(raw, SketchDocument):
        raw_map: Mapping[str, Any] = raw.to_dict()
    elif isinstance(raw, Mapping):
        raw_map = raw
    else:
        raise StudioValidationError("SketchDocument 必须为字典或 SketchDocument 对象。", code="INVALID_SKETCH")

    eff_wall_h = require_finite_float(default_wall_height_cm, "default_wall_height_cm", gt_val=0.0, max_val=5000.0)
    eff_wall_t = require_finite_float(default_wall_thickness_cm, "default_wall_thickness_cm", gt_val=0.0, max_val=1000.0)
    eff_door_h = require_finite_float(default_door_height_cm, "default_door_height_cm", gt_val=0.0, max_val=2000.0)
    eff_door_depth = max(40.0, eff_wall_t)

    warnings: list[str] = []
    mode = raw_map.get("mode", "topdown_xy")
    if mode not in VALID_SKETCH_MODES:
        raise StudioValidationError(
            f"不支持的画板模式 '{mode}'，仅支持 {VALID_SKETCH_MODES}。",
            code="INVALID_SKETCH_MODE",
        )
    is_2d = mode == "scene_2d"

    doc_id_raw = raw_map.get("id", "sketch_draft")
    doc_id = require_safe_id(doc_id_raw, field_name="id") if isinstance(doc_id_raw, str) and doc_id_raw.strip() else "sketch_draft"
    doc_title = clean_single_line_text(raw_map.get("title") or "未命名草图", field_name="title", max_len=120) or "未命名草图"
    version = require_int(raw_map.get("version", 2), "version", min_val=1, max_val=10)

    raw_grid = raw_map.get("grid_cm", 32 if is_2d else 100)
    grid_val = require_int(raw_grid, "grid_cm")
    if grid_val not in VALID_GRID_UNITS:
        raise StudioValidationError(
            f"grid_cm 必须为 {VALID_GRID_UNITS} 之一，收到 {grid_val}。",
            code="INVALID_GRID",
        )

    world_width_cm = require_finite_float(
        raw_map.get("world_width_cm", 1920.0 if is_2d else 2400.0),
        "world_width_cm",
        gt_val=0.0,
        max_val=50000.0,
    )
    world_depth_cm = require_finite_float(
        raw_map.get("world_depth_cm", 1080.0 if is_2d else 1600.0),
        "world_depth_cm",
        gt_val=0.0,
        max_val=50000.0,
    )

    raw_origin = raw_map.get("origin_cm", [0.0, 0.0, 0.0])
    if not isinstance(raw_origin, (list, tuple)) or len(raw_origin) != 3:
        raise StudioValidationError("origin_cm 必须为包含 3 个有限数值的数组 [x, y, z]。", code="INVALID_ORIGIN")
    origin_cm = [
        require_finite_float(raw_origin[0], "origin_cm[0]"),
        require_finite_float(raw_origin[1], "origin_cm[1]"),
        require_finite_float(raw_origin[2], "origin_cm[2]"),
    ]

    raw_origin_2d = raw_map.get("origin_2d", [0.0, 0.0])
    if not isinstance(raw_origin_2d, (list, tuple)) or len(raw_origin_2d) != 2:
        raise StudioValidationError("origin_2d 必须为包含 2 个有限数值的数组 [x, y]。", code="INVALID_ORIGIN")
    origin_2d = [
        require_finite_float(raw_origin_2d[0], "origin_2d[0]"),
        require_finite_float(raw_origin_2d[1], "origin_2d[1]"),
    ]

    # 多楼层元数据解析
    auto_stack_floors = require_bool(raw_map.get("auto_stack_floors", True), "auto_stack_floors")
    raw_floors = raw_map.get("floors")
    norm_floors: list[dict[str, Any]] = []
    if raw_floors is None:
        norm_floors.append(
            {
                "id": "F1",
                "name": "2D 主图层" if is_2d else "1F · 底层",
                "elevation_cm": 0.0,
                "height_cm": eff_wall_h,
                "visible": True,
                "has_slab": not is_2d,
            }
        )
    else:
        if not isinstance(raw_floors, (list, tuple)):
            raise StudioValidationError("字段 'floors' 必须为列表。", code="INVALID_FLOOR")
        if len(raw_floors) == 0:
            raise StudioValidationError("草图至少需要包含 1 个楼层。", code="INVALID_FLOOR")
        if len(raw_floors) > STUDIO_LIMITS["max_floors"]:
            raise StudioValidationError(
                f"楼层数量 {len(raw_floors)} 超过上限 {STUDIO_LIMITS['max_floors']}。",
                code="FLOOR_LIMIT_EXCEEDED",
            )
        seen_fids: set[str] = set()
        indexed_floors: list[tuple[float, int, dict[str, Any]]] = []
        for f_idx, fl in enumerate(raw_floors):
            if not isinstance(fl, Mapping):
                raise StudioValidationError(f"floors[{f_idx}] 必须为字典对象。", code="INVALID_FLOOR")
            raw_fid = fl.get("id")
            if not isinstance(raw_fid, str) or _has_forbidden_chars(raw_fid) or not _FLOOR_ID_RE.match(raw_fid.strip()):
                raise StudioValidationError(
                    f"floors[{f_idx}].id 非法（需匹配 [A-Za-z0-9_]{{1,16}}）：{raw_fid!r}。",
                    code="INVALID_FLOOR",
                )
            fid = raw_fid.strip()
            if fid in seen_fids:
                raise StudioValidationError(f"楼层 ID '{fid}' 重复。", code="INVALID_FLOOR")
            seen_fids.add(fid)
            fname = clean_single_line_text(fl.get("name") or fid, field_name=f"floors[{f_idx}].name", max_len=48) or fid
            f_elev = require_finite_float(
                fl.get("elevation_cm", 0.0), f"floors[{f_idx}].elevation_cm", min_val=-20000.0, max_val=20000.0
            )
            f_h = require_finite_float(
                fl["height_cm"] if "height_cm" in fl and fl["height_cm"] is not None else eff_wall_h,
                f"floors[{f_idx}].height_cm",
                gt_val=0.0,
                max_val=5000.0,
            )
            f_vis = require_bool(fl.get("visible", True), f"floors[{f_idx}].visible")
            f_slab = require_bool(fl.get("has_slab", not is_2d), f"floors[{f_idx}].has_slab")
            indexed_floors.append(
                (
                    f_elev,
                    f_idx,
                    {
                        "id": fid,
                        "name": fname,
                        "elevation_cm": f_elev,
                        "height_cm": f_h,
                        "visible": f_vis,
                        "has_slab": f_slab,
                    },
                )
            )
        indexed_floors.sort(key=lambda pair: (pair[0], pair[1]))
        norm_floors = [entry for _, _, entry in indexed_floors]

    floor_map: dict[str, dict[str, Any]] = {fl["id"]: fl for fl in norm_floors}
    default_floor_id = next((fl["id"] for fl in norm_floors if fl["elevation_cm"] >= 0.0), norm_floors[0]["id"])
    raw_active_fid = raw_map.get("active_floor_id")
    active_floor_id = (
        raw_active_fid.strip()
        if isinstance(raw_active_fid, str) and raw_active_fid.strip() in floor_map
        else default_floor_id
    )

    def _resolve_entity_floor(obj: Mapping[str, Any], field_label: str) -> str:
        raw_f = obj.get("floor_id")
        if raw_f is None or raw_f == "":
            return default_floor_id
        if not isinstance(raw_f, str):
            raise StudioValidationError(f"{field_label}.floor_id 必须为字符串。", code="INVALID_FLOOR")
        clean_f = raw_f.strip()
        if clean_f in floor_map:
            return clean_f
        warnings.append(
            f"{field_label} 引用了未知楼层 '{clean_single_line_text(clean_f, field_name='floor_id', max_len=24)}'，已归入默认楼层 '{default_floor_id}'。"
        )
        return default_floor_id

    raw_primitives = raw_map.get("primitives", [])
    raw_openings = raw_map.get("openings", [])
    raw_strokes = raw_map.get("strokes", [])
    raw_zones = raw_map.get("zones", [])
    raw_labels = raw_map.get("labels", [])
    for seq_name, seq_val, limit in (
        ("primitives", raw_primitives, STUDIO_LIMITS["max_primitives"]),
        ("openings", raw_openings, STUDIO_LIMITS["max_openings"]),
        ("strokes", raw_strokes, STUDIO_LIMITS["max_strokes"]),
        ("zones", raw_zones, STUDIO_LIMITS["max_zones"]),
        ("labels", raw_labels, STUDIO_LIMITS["max_labels"]),
    ):
        if not isinstance(seq_val, (list, tuple)):
            raise StudioValidationError(f"字段 '{seq_name}' 必须为列表。", code="INVALID_SKETCH")
        if len(seq_val) > limit:
            raise StudioValidationError(
                f"'{seq_name}' 数量 {len(seq_val)} 超过上限 {limit}。",
                code="SKETCH_LIMIT_EXCEEDED",
                details={"field": seq_name, "count": len(seq_val), "limit": limit},
            )

    norm_primitives: list[dict[str, Any]] = []
    norm_openings: list[dict[str, Any]] = []
    norm_strokes: list[dict[str, Any]] = []
    seen_opening_ids: set[str] = set()

    # 先归一化顶层 openings（若非 scene_2d 则保留并在编译器中参与门窗/楼板开洞）
    for oidx, op in enumerate(raw_openings):
        if not isinstance(op, Mapping):
            raise StudioValidationError(f"openings[{oidx}] 必须为字典对象。", code="INVALID_PRIMITIVE")
        op_id = require_safe_id(op.get("id") or f"op_{oidx}", field_name=f"openings[{oidx}].id")
        op_fid = _resolve_entity_floor(op, f"openings[{oidx}]")
        op_lock = require_lock(op.get("lock"), f"openings[{oidx}].lock")
        op_tag = clean_single_line_text(op.get("tag") or "", field_name="tag", max_len=80)
        op_kind = str(op.get("kind") or "opening").strip().lower()
        if op_kind in ("door", "window"):
            # 允许顶层 openings 列表携带门窗开洞
            norm_op = {
                "id": op_id,
                "kind": op_kind,
                "floor_id": op_fid,
                "lock": op_lock,
                "x": require_finite_float(op.get("x", 0.0), f"openings[{oidx}].x"),
                "y": require_finite_float(op.get("y", 0.0), f"openings[{oidx}].y"),
                "width_cm": require_finite_float(op.get("width_cm", 220.0 if op_kind == "door" else 180.0), f"openings[{oidx}].width_cm", gt_val=0.0, max_val=2000.0),
                "height_cm": require_finite_float(op.get("height_cm", eff_door_h if op_kind == "door" else 140.0), f"openings[{oidx}].height_cm", gt_val=0.0, max_val=2000.0),
                "depth_cm": require_finite_float(op.get("depth_cm", eff_door_depth), f"openings[{oidx}].depth_cm", gt_val=0.0, max_val=500.0),
                "angle_deg": require_finite_float(op.get("angle_deg", 0.0), f"openings[{oidx}].angle_deg"),
                "tag": op_tag,
            }
            if op_kind == "door":
                norm_op["style"] = str(op.get("style") or "rect").strip().lower()
            else:
                norm_op["sill_height_cm"] = require_finite_float(op.get("sill_height_cm", 100.0), f"openings[{oidx}].sill_height_cm", min_val=0.0, max_val=1000.0)
        else:
            norm_op = _normalize_opening_dict(
                op,
                field_label=f"openings[{oidx}]",
                pid=op_id,
                pfid=op_fid,
                plock=op_lock,
                ptag=op_tag,
            )
        norm_openings.append(norm_op)
        seen_opening_ids.add(op_id)

    for idx, item in enumerate(raw_primitives):
        if not isinstance(item, Mapping):
            raise StudioValidationError(f"primitives[{idx}] 必须为字典对象。", code="INVALID_PRIMITIVE")
        kind = item.get("kind")
        valid_kinds = PRIMITIVE_KINDS_2D if is_2d else PRIMITIVE_KINDS_3D
        if kind not in valid_kinds:
            raise StudioValidationError(
                f"primitives[{idx}] 的 kind '{kind}' 在模式 '{mode}' 下不受支持（支持：{valid_kinds}）。",
                code="INVALID_PRIMITIVE_KIND",
                details={"mode": mode, "kind": kind},
            )
        raw_pid = item.get("id") or f"p_{idx}"
        pid = require_safe_id(raw_pid, field_name=f"primitives[{idx}].id")
        ptag = clean_single_line_text(item.get("tag") or "", field_name="tag", max_len=80)
        pfid = _resolve_entity_floor(item, f"primitives[{idx}]")
        plock = require_lock(item.get("lock"), f"primitives[{idx}].lock")
        floor_default_h = float(floor_map[pfid]["height_cm"])

        if is_2d:
            if kind == "platform_2d":
                norm_primitives.append(
                    {
                        "id": pid,
                        "kind": "platform_2d",
                        "floor_id": pfid,
                        "lock": plock,
                        "x": require_finite_float(item.get("x"), f"primitives[{idx}].x"),
                        "y": require_finite_float(item.get("y"), f"primitives[{idx}].y"),
                        "width_px": require_finite_float(
                            item.get("width_px", 240.0), f"primitives[{idx}].width_px", gt_val=0.0, max_val=20000.0
                        ),
                        "height_px": require_finite_float(
                            item.get("height_px", 36.0), f"primitives[{idx}].height_px", gt_val=0.0, max_val=20000.0
                        ),
                        "angle_deg": require_finite_float(item.get("angle_deg", 0.0), f"primitives[{idx}].angle_deg"),
                        "one_way": require_bool(item.get("one_way", False), f"primitives[{idx}].one_way"),
                        "color_hex": require_hex_color(
                            item.get("color_hex"), f"primitives[{idx}].color_hex", default="#38bdf8"
                        ),
                        "tag": ptag,
                    }
                )
            elif kind == "wall_2d":
                if "x1" in item and "x2" in item:
                    x1 = require_finite_float(item.get("x1"), f"primitives[{idx}].x1")
                    y1 = require_finite_float(item.get("y1"), f"primitives[{idx}].y1")
                    x2 = require_finite_float(item.get("x2"), f"primitives[{idx}].x2")
                    y2 = require_finite_float(item.get("y2"), f"primitives[{idx}].y2")
                    thick = require_finite_float(
                        item.get("thickness_px", 32.0), f"primitives[{idx}].thickness_px", gt_val=0.0, max_val=2000.0
                    )
                    if math.hypot(x2 - x1, y2 - y1) < 1e-3:
                        warnings.append(f"已跳过零长度 2D 墙 '{pid}'。")
                        continue
                    norm_primitives.append(
                        {
                            "id": pid,
                            "kind": "wall_2d",
                            "floor_id": pfid,
                            "lock": plock,
                            "x1": x1,
                            "y1": y1,
                            "x2": x2,
                            "y2": y2,
                            "thickness_px": thick,
                            "color_hex": require_hex_color(
                                item.get("color_hex"), f"primitives[{idx}].color_hex", default="#64748b"
                            ),
                            "tag": ptag,
                        }
                    )
                else:
                    cx = require_finite_float(item.get("x"), f"primitives[{idx}].x")
                    cy = require_finite_float(item.get("y"), f"primitives[{idx}].y")
                    wpx = require_finite_float(
                        item.get("width_px", 32.0), f"primitives[{idx}].width_px", gt_val=0.0, max_val=20000.0
                    )
                    hpx = require_finite_float(
                        item.get("height_px", 240.0), f"primitives[{idx}].height_px", gt_val=0.0, max_val=20000.0
                    )
                    ang = require_finite_float(item.get("angle_deg", 0.0), f"primitives[{idx}].angle_deg")
                    norm_primitives.append(
                        {
                            "id": pid,
                            "kind": "wall_2d",
                            "floor_id": pfid,
                            "lock": plock,
                            "x": cx,
                            "y": cy,
                            "width_px": wpx,
                            "height_px": hpx,
                            "angle_deg": ang,
                            "color_hex": require_hex_color(
                                item.get("color_hex"), f"primitives[{idx}].color_hex", default="#64748b"
                            ),
                            "tag": ptag,
                        }
                    )
            elif kind == "tile_region_2d":
                tile_sz = require_int(item.get("tile_size_px", 32), f"primitives[{idx}].tile_size_px", min_val=8, max_val=512)
                cols = require_int(item.get("cols", 6), f"primitives[{idx}].cols", min_val=1, max_val=128)
                rows = require_int(item.get("rows", 2), f"primitives[{idx}].rows", min_val=1, max_val=128)
                raw_cells = item.get("cells")
                cells: list[list[int]] = []
                if raw_cells is not None:
                    if not isinstance(raw_cells, (list, tuple)):
                        raise StudioValidationError(f"primitives[{idx}].cells 必须为二维坐标列表。", code="INVALID_PRIMITIVE")
                    for cidx, cell in enumerate(raw_cells):
                        if not isinstance(cell, (list, tuple)) or len(cell) != 2:
                            raise StudioValidationError(f"primitives[{idx}].cells[{cidx}] 必须为 [cx, cy]。", code="INVALID_PRIMITIVE")
                        cells.append(
                            [
                                require_int(cell[0], f"primitives[{idx}].cells[{cidx}][0]", min_val=-2048, max_val=2048),
                                require_int(cell[1], f"primitives[{idx}].cells[{cidx}][1]", min_val=-2048, max_val=2048),
                            ]
                        )
                else:
                    for rr in range(rows):
                        for cc in range(cols):
                            cells.append([cc, rr])
                norm_primitives.append(
                    {
                        "id": pid,
                        "kind": "tile_region_2d",
                        "floor_id": pfid,
                        "lock": plock,
                        "x": require_finite_float(item.get("x", 0.0), f"primitives[{idx}].x"),
                        "y": require_finite_float(item.get("y", 0.0), f"primitives[{idx}].y"),
                        "cols": cols,
                        "rows": rows,
                        "tile_size_px": tile_sz,
                        "cells": cells,
                        "color_hex": require_hex_color(
                            item.get("color_hex"), f"primitives[{idx}].color_hex", default="#0ea5e9"
                        ),
                        "tag": ptag,
                    }
                )
            elif kind == "hazard_2d":
                norm_primitives.append(
                    {
                        "id": pid,
                        "kind": "hazard_2d",
                        "floor_id": pfid,
                        "lock": plock,
                        "x": require_finite_float(item.get("x"), f"primitives[{idx}].x"),
                        "y": require_finite_float(item.get("y"), f"primitives[{idx}].y"),
                        "width_px": require_finite_float(
                            item.get("width_px", 120.0), f"primitives[{idx}].width_px", gt_val=0.0, max_val=10000.0
                        ),
                        "height_px": require_finite_float(
                            item.get("height_px", 24.0), f"primitives[{idx}].height_px", gt_val=0.0, max_val=10000.0
                        ),
                        "angle_deg": require_finite_float(item.get("angle_deg", 0.0), f"primitives[{idx}].angle_deg"),
                        "damage": require_finite_float(
                            item.get("damage", 25.0), f"primitives[{idx}].damage", min_val=0.0, max_val=10000.0
                        ),
                        "color_hex": require_hex_color(
                            item.get("color_hex"), f"primitives[{idx}].color_hex", default="#f43f5e"
                        ),
                        "tag": ptag,
                    }
                )
            elif kind == "light_2d":
                norm_primitives.append(
                    {
                        "id": pid,
                        "kind": "light_2d",
                        "floor_id": pfid,
                        "lock": plock,
                        "x": require_finite_float(item.get("x"), f"primitives[{idx}].x"),
                        "y": require_finite_float(item.get("y"), f"primitives[{idx}].y"),
                        "energy": require_finite_float(
                            item.get("energy", 1.2), f"primitives[{idx}].energy", min_val=0.0, max_val=64.0
                        ),
                        "texture_scale": require_finite_float(
                            item.get("texture_scale", 3.0), f"primitives[{idx}].texture_scale", gt_val=0.0, max_val=64.0
                        ),
                        "color_hex": require_hex_color(
                            item.get("color_hex"), f"primitives[{idx}].color_hex", default="#fde047"
                        ),
                        "tag": ptag,
                    }
                )
            elif kind == "spawn_2d":
                norm_primitives.append(
                    {
                        "id": pid,
                        "kind": "spawn_2d",
                        "floor_id": pfid,
                        "lock": plock,
                        "x": require_finite_float(item.get("x"), f"primitives[{idx}].x"),
                        "y": require_finite_float(item.get("y"), f"primitives[{idx}].y"),
                        "facing_deg": require_finite_float(item.get("facing_deg", 0.0), f"primitives[{idx}].facing_deg"),
                        "tag": ptag,
                    }
                )
            elif kind == "target_2d":
                norm_primitives.append(
                    {
                        "id": pid,
                        "kind": "target_2d",
                        "floor_id": pfid,
                        "lock": plock,
                        "x": require_finite_float(item.get("x"), f"primitives[{idx}].x"),
                        "y": require_finite_float(item.get("y"), f"primitives[{idx}].y"),
                        "radius_px": require_finite_float(
                            item.get("radius_px", 28.0), f"primitives[{idx}].radius_px", gt_val=0.0, max_val=1000.0
                        ),
                        "color_hex": require_hex_color(
                            item.get("color_hex"), f"primitives[{idx}].color_hex", default="#10b981"
                        ),
                        "tag": ptag,
                    }
                )
            elif kind == "prop_2d":
                shape_2d = str(item.get("shape") or "rect").strip().lower()
                if shape_2d not in VALID_PROP_SHAPES_2D:
                    raise StudioValidationError(
                        f"primitives[{idx}].shape '{shape_2d}' 仅支持 {VALID_PROP_SHAPES_2D}。",
                        code="INVALID_PRIMITIVE",
                    )
                norm_primitives.append(
                    {
                        "id": pid,
                        "kind": "prop_2d",
                        "floor_id": pfid,
                        "lock": plock,
                        "name": clean_single_line_text(item.get("name") or pid, field_name="name", max_len=64) or pid,
                        "x": require_finite_float(item.get("x"), f"primitives[{idx}].x"),
                        "y": require_finite_float(item.get("y"), f"primitives[{idx}].y"),
                        "width_px": require_finite_float(
                            item.get("width_px", 48.0), f"primitives[{idx}].width_px", gt_val=0.0, max_val=10000.0
                        ),
                        "height_px": require_finite_float(
                            item.get("height_px", 48.0), f"primitives[{idx}].height_px", gt_val=0.0, max_val=10000.0
                        ),
                        "angle_deg": require_finite_float(item.get("angle_deg", 0.0), f"primitives[{idx}].angle_deg"),
                        "shape": shape_2d,
                        "color_hex": require_hex_color(
                            item.get("color_hex"), f"primitives[{idx}].color_hex", default="#a855f7"
                        ),
                        "tag": ptag,
                    }
                )
            elif kind == "stroke_2d":
                st = _normalize_stroke_dict(
                    item,
                    field_label=f"primitives[{idx}]",
                    sid=pid,
                    sfid=pfid,
                    slock=plock,
                    warnings=warnings,
                    is_2d=True,
                )
                if st is not None:
                    norm_primitives.append(st)
            continue

        # ----------------------- 3D Primitives -----------------------
        if kind == "wall":
            x1 = require_finite_float(item.get("x1"), f"primitives[{idx}].x1")
            y1 = require_finite_float(item.get("y1"), f"primitives[{idx}].y1")
            x2 = require_finite_float(item.get("x2"), f"primitives[{idx}].x2")
            y2 = require_finite_float(item.get("y2"), f"primitives[{idx}].y2")
            thickness = require_finite_float(
                item["thickness_cm"] if "thickness_cm" in item else eff_wall_t,
                f"primitives[{idx}].thickness_cm",
                gt_val=0.0,
                max_val=1000.0,
            )
            height = require_finite_float(
                item["height_cm"] if "height_cm" in item else floor_default_h,
                f"primitives[{idx}].height_cm",
                gt_val=0.0,
                max_val=5000.0,
            )
            if math.hypot(x2 - x1, y2 - y1) < 1e-3:
                warnings.append(f"已跳过零长度墙段 '{pid}'（起点与终点距离小于 0.001 cm）。")
                continue
            wall_entry: dict[str, Any] = {
                "id": pid,
                "kind": "wall",
                "floor_id": pfid,
                "lock": plock,
                "x1": x1,
                "y1": y1,
                "x2": x2,
                "y2": y2,
                "thickness_cm": thickness,
                "height_cm": height,
                "tag": ptag,
            }
            if item.get("depth_cm") is not None:
                wall_entry["depth_cm"] = require_finite_float(
                    item.get("depth_cm"), f"primitives[{idx}].depth_cm", gt_val=0.0, max_val=2000.0
                )
            norm_primitives.append(wall_entry)

        elif kind == "floor":
            norm_primitives.append(
                {
                    "id": pid,
                    "kind": "floor",
                    "floor_id": pfid,
                    "lock": plock,
                    "x": require_finite_float(item.get("x", 0.0), f"primitives[{idx}].x"),
                    "y": require_finite_float(item.get("y", 0.0), f"primitives[{idx}].y"),
                    "z_cm": require_finite_float(item.get("z_cm", 0.0), f"primitives[{idx}].z_cm"),
                    "width_cm": require_finite_float(
                        item.get("width_cm", 800.0), f"primitives[{idx}].width_cm", gt_val=0.0, max_val=50000.0
                    ),
                    "depth_cm": require_finite_float(
                        item.get("depth_cm", 800.0), f"primitives[{idx}].depth_cm", gt_val=0.0, max_val=50000.0
                    ),
                    "thickness_cm": require_finite_float(
                        item.get("thickness_cm", 20.0), f"primitives[{idx}].thickness_cm", gt_val=0.0, max_val=500.0
                    ),
                    "angle_deg": require_finite_float(item.get("angle_deg", 0.0), f"primitives[{idx}].angle_deg"),
                    "tag": ptag,
                }
            )

        elif kind == "roof":
            norm_primitives.append(
                {
                    "id": pid,
                    "kind": "roof",
                    "floor_id": pfid,
                    "lock": plock,
                    "x": require_finite_float(item.get("x", 0.0), f"primitives[{idx}].x"),
                    "y": require_finite_float(item.get("y", 0.0), f"primitives[{idx}].y"),
                    "z_cm": require_finite_float(
                        item["z_cm"] if "z_cm" in item and item["z_cm"] is not None else floor_default_h,
                        f"primitives[{idx}].z_cm",
                    ),
                    "width_cm": require_finite_float(
                        item.get("width_cm", 800.0), f"primitives[{idx}].width_cm", gt_val=0.0, max_val=50000.0
                    ),
                    "depth_cm": require_finite_float(
                        item.get("depth_cm", 800.0), f"primitives[{idx}].depth_cm", gt_val=0.0, max_val=50000.0
                    ),
                    "thickness_cm": require_finite_float(
                        item.get("thickness_cm", 24.0), f"primitives[{idx}].thickness_cm", gt_val=0.0, max_val=500.0
                    ),
                    "angle_deg": require_finite_float(item.get("angle_deg", 0.0), f"primitives[{idx}].angle_deg"),
                    "pitch_deg": require_finite_float(
                        item.get("pitch_deg", 0.0), f"primitives[{idx}].pitch_deg", min_val=-60.0, max_val=60.0
                    ),
                    "tag": ptag,
                }
            )

        elif kind == "arch":
            norm_primitives.append(
                {
                    "id": pid,
                    "kind": "arch",
                    "floor_id": pfid,
                    "lock": plock,
                    "x": require_finite_float(item.get("x", 0.0), f"primitives[{idx}].x"),
                    "y": require_finite_float(item.get("y", 0.0), f"primitives[{idx}].y"),
                    "z_cm": require_finite_float(item.get("z_cm", 0.0), f"primitives[{idx}].z_cm"),
                    "width_cm": require_finite_float(
                        item.get("width_cm", item.get("span_cm", 420.0)),
                        f"primitives[{idx}].width_cm",
                        min_val=80.0,
                        max_val=5000.0,
                    ),
                    "depth_cm": require_finite_float(
                        item.get("depth_cm", 60.0), f"primitives[{idx}].depth_cm", min_val=10.0, max_val=1000.0
                    ),
                    "height_cm": require_finite_float(
                        item["height_cm"] if "height_cm" in item and item["height_cm"] is not None else floor_default_h,
                        f"primitives[{idx}].height_cm",
                        min_val=120.0,
                        max_val=5000.0,
                    ),
                    "segments": require_int(item.get("segments", 7), f"primitives[{idx}].segments", min_val=3, max_val=16),
                    "angle_deg": require_finite_float(item.get("angle_deg", 0.0), f"primitives[{idx}].angle_deg"),
                    "tag": ptag,
                }
            )

        elif kind == "prop":
            shape_3d = str(item.get("shape") or "box").strip().lower()
            if shape_3d not in VALID_PROP_SHAPES_3D:
                raise StudioValidationError(
                    f"primitives[{idx}].shape '{shape_3d}' 仅支持 {VALID_PROP_SHAPES_3D}。",
                    code="INVALID_PRIMITIVE",
                )
            norm_primitives.append(
                {
                    "id": pid,
                    "kind": "prop",
                    "floor_id": pfid,
                    "lock": plock,
                    "name": clean_single_line_text(item.get("name") or pid, field_name="name", max_len=64) or pid,
                    "shape": shape_3d,
                    "x": require_finite_float(item.get("x", 0.0), f"primitives[{idx}].x"),
                    "y": require_finite_float(item.get("y", 0.0), f"primitives[{idx}].y"),
                    "z_cm": require_finite_float(item.get("z_cm", 0.0), f"primitives[{idx}].z_cm"),
                    "width_cm": require_finite_float(
                        item.get("width_cm", 100.0), f"primitives[{idx}].width_cm", gt_val=0.0, max_val=5000.0
                    ),
                    "depth_cm": require_finite_float(
                        item.get("depth_cm", 100.0), f"primitives[{idx}].depth_cm", gt_val=0.0, max_val=5000.0
                    ),
                    "height_cm": require_finite_float(
                        item.get("height_cm", 100.0), f"primitives[{idx}].height_cm", gt_val=0.0, max_val=5000.0
                    ),
                    "angle_deg": require_finite_float(item.get("angle_deg", 0.0), f"primitives[{idx}].angle_deg"),
                    "color_hex": require_hex_color(
                        item.get("color_hex"), f"primitives[{idx}].color_hex", default="#f59e0b"
                    ),
                    "tag": ptag,
                }
            )

        elif kind == "door":
            d_style = str(item.get("style") or "rect").strip().lower()
            if d_style not in VALID_DOOR_STYLES:
                raise StudioValidationError(
                    f"primitives[{idx}].style '{d_style}' 仅支持 {VALID_DOOR_STYLES}。",
                    code="INVALID_PRIMITIVE",
                )
            norm_primitives.append(
                {
                    "id": pid,
                    "kind": "door",
                    "floor_id": pfid,
                    "lock": plock,
                    "style": d_style,
                    "x": require_finite_float(item.get("x"), f"primitives[{idx}].x"),
                    "y": require_finite_float(item.get("y"), f"primitives[{idx}].y"),
                    "width_cm": require_finite_float(
                        item.get("width_cm", 220.0), f"primitives[{idx}].width_cm", gt_val=0.0, max_val=2000.0
                    ),
                    "height_cm": require_finite_float(
                        item["height_cm"] if "height_cm" in item else eff_door_h,
                        f"primitives[{idx}].height_cm",
                        gt_val=0.0,
                        max_val=2000.0,
                    ),
                    "depth_cm": require_finite_float(
                        item["depth_cm"] if "depth_cm" in item else eff_door_depth,
                        f"primitives[{idx}].depth_cm",
                        gt_val=0.0,
                        max_val=500.0,
                    ),
                    "angle_deg": require_finite_float(item.get("angle_deg", 0.0), f"primitives[{idx}].angle_deg"),
                    "tag": ptag,
                }
            )

        elif kind == "window":
            norm_primitives.append(
                {
                    "id": pid,
                    "kind": "window",
                    "floor_id": pfid,
                    "lock": plock,
                    "x": require_finite_float(item.get("x"), f"primitives[{idx}].x"),
                    "y": require_finite_float(item.get("y"), f"primitives[{idx}].y"),
                    "width_cm": require_finite_float(
                        item.get("width_cm", 180.0), f"primitives[{idx}].width_cm", gt_val=0.0, max_val=2000.0
                    ),
                    "height_cm": require_finite_float(
                        item.get("height_cm", 140.0), f"primitives[{idx}].height_cm", gt_val=0.0, max_val=1200.0
                    ),
                    "sill_height_cm": require_finite_float(
                        item.get("sill_height_cm", 100.0),
                        f"primitives[{idx}].sill_height_cm",
                        min_val=0.0,
                        max_val=1000.0,
                    ),
                    "depth_cm": require_finite_float(
                        item["depth_cm"] if "depth_cm" in item else eff_door_depth,
                        f"primitives[{idx}].depth_cm",
                        gt_val=0.0,
                        max_val=500.0,
                    ),
                    "angle_deg": require_finite_float(item.get("angle_deg", 0.0), f"primitives[{idx}].angle_deg"),
                    "tag": ptag,
                }
            )

        elif kind == "pillar":
            shape = str(item.get("shape", "cylinder")).strip().lower()
            if shape not in VALID_PILLAR_SHAPES:
                raise StudioValidationError(
                    f"primitives[{idx}].shape '{shape}' 仅支持 {VALID_PILLAR_SHAPES}。",
                    code="INVALID_PRIMITIVE",
                )
            norm_primitives.append(
                {
                    "id": pid,
                    "kind": "pillar",
                    "floor_id": pfid,
                    "lock": plock,
                    "x": require_finite_float(item.get("x"), f"primitives[{idx}].x"),
                    "y": require_finite_float(item.get("y"), f"primitives[{idx}].y"),
                    "radius_cm": require_finite_float(
                        item.get("radius_cm", 45.0), f"primitives[{idx}].radius_cm", gt_val=0.0, max_val=1000.0
                    ),
                    "height_cm": require_finite_float(
                        item["height_cm"] if "height_cm" in item else floor_default_h,
                        f"primitives[{idx}].height_cm",
                        gt_val=0.0,
                        max_val=5000.0,
                    ),
                    "shape": shape,
                    "tag": ptag,
                }
            )

        elif kind == "cover":
            norm_primitives.append(
                {
                    "id": pid,
                    "kind": "cover",
                    "floor_id": pfid,
                    "lock": plock,
                    "x": require_finite_float(item.get("x"), f"primitives[{idx}].x"),
                    "y": require_finite_float(item.get("y"), f"primitives[{idx}].y"),
                    "width_cm": require_finite_float(
                        item.get("width_cm", 180.0), f"primitives[{idx}].width_cm", gt_val=0.0, max_val=2000.0
                    ),
                    "depth_cm": require_finite_float(
                        item.get("depth_cm", 50.0), f"primitives[{idx}].depth_cm", gt_val=0.0, max_val=2000.0
                    ),
                    "height_cm": require_finite_float(
                        item.get("height_cm", 115.0), f"primitives[{idx}].height_cm", gt_val=0.0, max_val=2000.0
                    ),
                    "angle_deg": require_finite_float(item.get("angle_deg", 0.0), f"primitives[{idx}].angle_deg"),
                    "tag": ptag,
                }
            )

        elif kind == "light":
            light_type = str(item.get("light_type") or "omni").strip().lower()
            if light_type not in VALID_LIGHT_TYPES_3D:
                raise StudioValidationError(
                    f"primitives[{idx}].light_type '{light_type}' 仅支持 {VALID_LIGHT_TYPES_3D}。",
                    code="INVALID_PRIMITIVE",
                )
            norm_primitives.append(
                {
                    "id": pid,
                    "kind": "light",
                    "floor_id": pfid,
                    "lock": plock,
                    "light_type": light_type,
                    "x": require_finite_float(item.get("x"), f"primitives[{idx}].x"),
                    "y": require_finite_float(item.get("y"), f"primitives[{idx}].y"),
                    "z_cm": require_finite_float(item.get("z_cm", 320.0), f"primitives[{idx}].z_cm"),
                    "intensity_cd": require_finite_float(
                        item.get("intensity_cd", item.get("energy", 320.0)),
                        f"primitives[{idx}].intensity_cd",
                        min_val=0.0,
                        max_val=100000.0,
                    ),
                    "color_hex": require_hex_color(
                        item.get("color_hex"), f"primitives[{idx}].color_hex", default="#38bdf8"
                    ),
                    "tag": ptag,
                }
            )

        elif kind in ("player_start", "spawn"):
            norm_primitives.append(
                {
                    "id": pid,
                    "kind": kind,
                    "floor_id": pfid,
                    "lock": plock,
                    "x": require_finite_float(item.get("x"), f"primitives[{idx}].x"),
                    "y": require_finite_float(item.get("y"), f"primitives[{idx}].y"),
                    "z_cm": require_finite_float(item.get("z_cm", 100.0), f"primitives[{idx}].z_cm"),
                    "yaw_deg": require_finite_float(item.get("yaw_deg", 0.0), f"primitives[{idx}].yaw_deg"),
                    "tag": ptag,
                }
            )

        elif kind == "target":
            norm_primitives.append(
                {
                    "id": pid,
                    "kind": "target",
                    "floor_id": pfid,
                    "lock": plock,
                    "x": require_finite_float(item.get("x"), f"primitives[{idx}].x"),
                    "y": require_finite_float(item.get("y"), f"primitives[{idx}].y"),
                    "z_cm": require_finite_float(item.get("z_cm", 150.0), f"primitives[{idx}].z_cm"),
                    "radius_cm": require_finite_float(
                        item.get("radius_cm", 45.0), f"primitives[{idx}].radius_cm", gt_val=0.0, max_val=500.0
                    ),
                    "tag": ptag,
                }
            )

        elif kind == "stair":
            style = str(item.get("style") or "straight").strip().lower()
            if style not in VALID_STAIR_STYLES:
                raise StudioValidationError(
                    f"primitives[{idx}].style '{style}' 仅支持 {VALID_STAIR_STYLES}。",
                    code="INVALID_PRIMITIVE",
                )
            st_h = require_finite_float(
                item["height_cm"] if "height_cm" in item and item["height_cm"] is not None else floor_default_h,
                f"primitives[{idx}].height_cm",
                gt_val=0.0,
                max_val=5000.0,
            )
            raw_steps = item.get("steps")
            if raw_steps is None or raw_steps == "":
                st_steps = max(6 if style == "spiral" else 4, min(12, int(round(st_h / 34.0))))
            else:
                st_steps = require_int(raw_steps, f"primitives[{idx}].steps", min_val=3, max_val=16)
            norm_primitives.append(
                {
                    "id": pid,
                    "kind": "stair",
                    "floor_id": pfid,
                    "lock": plock,
                    "style": style,
                    "x": require_finite_float(item.get("x"), f"primitives[{idx}].x"),
                    "y": require_finite_float(item.get("y"), f"primitives[{idx}].y"),
                    "z_cm": require_finite_float(
                        item.get("z_cm", 0.0), f"primitives[{idx}].z_cm", min_val=-5000.0, max_val=10000.0
                    ),
                    "width_cm": require_finite_float(
                        item.get("width_cm", 220.0 if style == "spiral" else 140.0),
                        f"primitives[{idx}].width_cm",
                        min_val=50.0,
                        max_val=2000.0,
                    ),
                    "depth_cm": require_finite_float(
                        item.get("depth_cm", 220.0 if style == "spiral" else 280.0),
                        f"primitives[{idx}].depth_cm",
                        min_val=80.0,
                        max_val=3000.0,
                    ),
                    "height_cm": st_h,
                    "steps": st_steps,
                    "angle_deg": require_finite_float(item.get("angle_deg", 0.0), f"primitives[{idx}].angle_deg"),
                    "clockwise": require_bool(item.get("clockwise", True), f"primitives[{idx}].clockwise"),
                    "has_railing": require_bool(
                        item.get("has_railing", style == "straight"), f"primitives[{idx}].has_railing"
                    ),
                    "tag": ptag,
                }
            )

        elif kind == "opening":
            norm_op = _normalize_opening_dict(
                item,
                field_label=f"primitives[{idx}]",
                pid=pid,
                pfid=pfid,
                plock=plock,
                ptag=ptag,
            )
            norm_primitives.append(norm_op)
            if pid not in seen_opening_ids:
                norm_openings.append(copy.deepcopy(norm_op))
                seen_opening_ids.add(pid)

        elif kind == "custom":
            raw_cname = item.get("name")
            if raw_cname is not None and not isinstance(raw_cname, str):
                raise StudioValidationError(f"primitives[{idx}].name 必须为字符串。", code="INVALID_CUSTOM_NAME")
            cname = clean_single_line_text(raw_cname or "", field_name=f"primitives[{idx}].name", max_len=64)
            if not cname:
                raise StudioValidationError(
                    f"自定义元素 primitives[{idx}] 必须填写非空名称 (name)。",
                    code="INVALID_CUSTOM_NAME",
                )
            cnote = clean_single_line_text(item.get("note") or "", field_name=f"primitives[{idx}].note", max_len=240)
            norm_primitives.append(
                {
                    "id": pid,
                    "kind": "custom",
                    "floor_id": pfid,
                    "lock": plock,
                    "name": cname,
                    "note": cnote,
                    "x": require_finite_float(item.get("x"), f"primitives[{idx}].x"),
                    "y": require_finite_float(item.get("y"), f"primitives[{idx}].y"),
                    "z_cm": require_finite_float(
                        item.get("z_cm", 0.0), f"primitives[{idx}].z_cm", min_val=-5000.0, max_val=10000.0
                    ),
                    "width_cm": require_finite_float(
                        item.get("width_cm", 120.0), f"primitives[{idx}].width_cm", gt_val=0.0, max_val=5000.0
                    ),
                    "depth_cm": require_finite_float(
                        item.get("depth_cm", 120.0), f"primitives[{idx}].depth_cm", gt_val=0.0, max_val=5000.0
                    ),
                    "height_cm": require_finite_float(
                        item.get("height_cm", 120.0), f"primitives[{idx}].height_cm", gt_val=0.0, max_val=5000.0
                    ),
                    "angle_deg": require_finite_float(item.get("angle_deg", 0.0), f"primitives[{idx}].angle_deg"),
                    "color_hex": require_hex_color(
                        item.get("color_hex"), f"primitives[{idx}].color_hex", default="#f59e0b"
                    ),
                    "tag": ptag,
                }
            )

        elif kind == "stroke":
            st = _normalize_stroke_dict(
                item,
                field_label=f"primitives[{idx}]",
                sid=pid,
                sfid=pfid,
                slock=plock,
                warnings=warnings,
                is_2d=False,
            )
            if st is not None:
                norm_strokes.append(st)

    for idx, stroke in enumerate(raw_strokes):
        if not isinstance(stroke, Mapping):
            raise StudioValidationError(f"strokes[{idx}] 必须为字典对象。", code="INVALID_STROKE")
        sid = require_safe_id(stroke.get("id") or f"s_{idx}", field_name=f"strokes[{idx}].id")
        sfid = _resolve_entity_floor(stroke, f"strokes[{idx}]")
        slock = require_lock(stroke.get("lock"), f"strokes[{idx}].lock")
        st = _normalize_stroke_dict(
            stroke,
            field_label=f"strokes[{idx}]",
            sid=sid,
            sfid=sfid,
            slock=slock,
            warnings=warnings,
            is_2d=is_2d,
        )
        if st is not None:
            norm_strokes.append(st)

    norm_zones: list[dict[str, Any]] = []
    for idx, zone in enumerate(raw_zones):
        if not isinstance(zone, Mapping):
            raise StudioValidationError(f"zones[{idx}] 必须为字典对象。", code="INVALID_ZONE")
        zid = require_safe_id(zone.get("id") or f"z_{idx}", field_name=f"zones[{idx}].id")
        norm_zones.append(
            {
                "id": zid,
                "floor_id": _resolve_entity_floor(zone, f"zones[{idx}]"),
                "x": require_finite_float(zone.get("x"), f"zones[{idx}].x"),
                "y": require_finite_float(zone.get("y"), f"zones[{idx}].y"),
                "w": require_finite_float(zone.get("w"), f"zones[{idx}].w", gt_val=0.0),
                "h": require_finite_float(zone.get("h"), f"zones[{idx}].h", gt_val=0.0),
                "color_hex": require_hex_color(zone.get("color_hex"), f"zones[{idx}].color_hex", default="#6366f1"),
                "label": clean_single_line_text(zone.get("label") or f"分区 {idx + 1}", field_name="label", max_len=120),
            }
        )

    norm_labels: list[dict[str, Any]] = []
    for idx, label in enumerate(raw_labels):
        if not isinstance(label, Mapping):
            raise StudioValidationError(f"labels[{idx}] 必须为字典对象。", code="INVALID_LABEL")
        lid = require_safe_id(label.get("id") or f"lb_{idx}", field_name=f"labels[{idx}].id")
        norm_labels.append(
            {
                "id": lid,
                "floor_id": _resolve_entity_floor(label, f"labels[{idx}]"),
                "x": require_finite_float(label.get("x"), f"labels[{idx}].x"),
                "y": require_finite_float(label.get("y"), f"labels[{idx}].y"),
                "text": clean_single_line_text(label.get("text") or "", field_name="text", max_len=160),
            }
        )

    normalized: dict[str, Any] = {
        "id": doc_id,
        "title": doc_title,
        "version": version,
        "mode": mode,
        "grid_cm": grid_val,
        "world_width_cm": world_width_cm,
        "world_depth_cm": world_depth_cm,
        "origin_cm": origin_cm,
        "origin_2d": origin_2d,
        "active_floor_id": active_floor_id,
        "auto_stack_floors": auto_stack_floors,
        "floors": norm_floors,
        "openings": norm_openings,
        "primitives": norm_primitives,
        "strokes": norm_strokes,
        "zones": norm_zones,
        "labels": norm_labels,
    }
    return normalized, warnings
