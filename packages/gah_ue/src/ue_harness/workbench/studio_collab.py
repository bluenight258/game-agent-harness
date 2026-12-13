"""UE5 Agent Harness 创作工坊 × AI 对话即时协作引擎（studio_collab.py）。

本模块实现“在 AI 对话区发消息即可直接修改上方创作工坊画板”的双向协同契约：
1. **画板快照清洗（`sanitize_studio_context`）**：将前端传来的画板图元、选中对象、
   当前楼层与世界尺寸做有限数与数量上限清洗，防止畸形载荷或超大上下文拖慢推理。
2. **三级结构锁安全校验（`validate_and_filter_studio_ops`）**：所有来自 AI（无论
   Mock 免 Key 演练还是真实 LLM）的画板原子改动操作（`studio_ops`）必须经过白名单、
   坐标夹逼与结构锁校验；凡目标图元带有 `lock == "locked"`，移动/修改/删除/清空操作
   一律确定性拦截并记录至 `blocked_ops`，确保与白模精修护栏口径一致。
3. **双通道协同规划**：
   - **真实 LLM 通道**：通过 `build_studio_collab_system_appendix` 仅在请求启用画板协作时
     向系统提示词追加精简画板上下文与 `studio_ops` JSON 输出约定（**绝不修改 4 元工具
     Schema，保证 UE 首轮 Schema Token 严格守恒 `289`**），再用 `extract_studio_ops_from_reply`
     提取并校验补丁。
   - **Mock 免 Key 演练通道**：`plan_mock_studio_ops` 提供基于规则与几何排布算法的中文
     自然语言解析器，支持数量/方位/坐标/网格吸附/对称排布/选中项指代/三级锁切换与清空，
     不填 API Key 也能立刻体验即时协作。
"""

from __future__ import annotations

import copy
import json
import math
import re
from typing import Any, Mapping, Sequence
import uuid

from ue_harness.workbench.semantic_fusion import (
    build_semantic_entities_prompt_section,
    cluster_semantic_entities,
    valid_entity_uid,
)

# 允许 AI 发起的画板原子操作白名单
ALLOWED_STUDIO_OP_TYPES: frozenset[str] = frozenset(
    {
        "add_primitive",
        "update_primitive",
        "move_primitive",
        "delete_primitive",
        "set_lock",
        "add_zone",
        "add_label",
        "set_intent",
        "clear_primitives",
    }
)

# 与 studio.js 对齐的合法图元种类集合
ALLOWED_PRIMITIVE_KINDS: frozenset[str] = frozenset(
    {
        "wall",
        "door",
        "window",
        "pillar",
        "cover",
        "stair",
        "opening",
        "light",
        "spawn",
        "target",
        "custom",
    }
)

# 合法三级结构锁枚举
ALLOWED_LOCK_LEVELS: frozenset[str] = frozenset({"locked", "protected", "editable"})

# 安全上限与坐标夹逼边界（单位：cm，Unreal 左手 Z-Up 厘米坐标）
MAX_CONTEXT_PRIMITIVES = 200
MAX_CONTEXT_ZONES = 64
MAX_CONTEXT_LABELS = 64
MAX_OPS_PER_TURN = 40
COORD_LIMIT_CM = 20000.0
HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")

# 匹配真实 LLM 回复中的 ```studio_ops ... ``` 结构化补丁代码块
_STUDIO_OPS_BLOCK_RE = re.compile(
    r"```studio_ops\s*(.*?)\s*```",
    flags=re.IGNORECASE | re.DOTALL,
)

# 中文数字到阿拉伯数字映射（用于解析“加四根柱子”“放两个掩体”等自然语言）
_CN_NUM_MAP: dict[str, int] = {
    "一": 1,
    "二": 2,
    "两": 2,
    "俩": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
    "十": 10,
    "十二": 12,
}

# 旧版 6 项经典 UE 护栏演练提示词关键词：保留给原 MockDemoProvider 工具链演练，不抢占路由
_LEGACY_HARNESS_DEMO_PATTERNS: tuple[str, ...] = (
    "sm_pillar",
    "旧资产",
    "ask 审批",
    "pie",
    "禁存盘",
    "静默写",
    "撤销上一笔事务",
    "查询当前关卡与工具集",
    "## 画板草图摘要",
)


def _finite_float(val: Any, default: float, *, lo: float = -COORD_LIMIT_CM, hi: float = COORD_LIMIT_CM) -> float:
    """安全转换有限浮点数并夹逼到 [lo, hi] 区间，杜绝 NaN/Inf。"""
    try:
        num = float(val)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(num):
        return default
    return round(max(lo, min(hi, num)), 1)


def _snap_to_grid(value: float, grid_cm: float) -> float:
    """网格吸附算法：按 grid_cm 的整数倍四舍五入，使 AI 生成的白模与手工网格严丝合缝。"""
    step = grid_cm if grid_cm > 0 else 100.0
    return round(round(value / step) * step, 1)


def _clean_text(raw: Any, max_len: int = 64) -> str:
    """清洗单行语义文本，去除换行并限制长度。"""
    return re.sub(r"[\r\n\t]+", " ", str(raw or "")).strip()[:max_len]


def _clean_hex(raw: Any, fallback: str = "#10b981") -> str:
    """校验 6 位十六进制色值，非法时回退默认语义色。"""
    text = str(raw or "").strip()
    return text if HEX_COLOR_RE.match(text) else fallback


def _new_id(prefix: str) -> str:
    """生成全局唯一的 AI 协作图元短 ID（带 ai_ 前缀便于回溯与高亮）。"""
    return f"ai_{prefix}_{uuid.uuid4().hex[:6]}"


def sanitize_studio_context(raw: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """清洗并标准化前端上报的创作工坊画板上下文快照。

    算法说明：
    1. 校验 `allow_edit` 开关（默认 True），提取当前楼层 ID、层高、画布世界宽高与网格步长。
    2. 截断并标准化最多 `MAX_CONTEXT_PRIMITIVES` 个图元摘要，仅保留几何定位、语义名、
       标签与三级锁状态，避免将无关大字段传入模型上下文。
    """
    if not isinstance(raw, Mapping):
        return None

    allow_edit = bool(raw.get("allow_edit", True))
    mode = "elevation_xz" if raw.get("mode") == "elevation_xz" else "topdown_xy"
    grid_cm = _finite_float(raw.get("grid_cm"), 100.0, lo=10.0, hi=1000.0)
    world_w = _finite_float(raw.get("world_width_cm"), 2400.0, lo=400.0, hi=20000.0)
    world_d = _finite_float(raw.get("world_depth_cm"), 1800.0, lo=400.0, hi=20000.0)
    active_floor_id = _clean_text(raw.get("active_floor_id") or "F1", 16) or "F1"
    floor_height_cm = _finite_float(raw.get("floor_height_cm"), 360.0, lo=100.0, hi=5000.0)
    selected_id = _clean_text(raw.get("selected_id") or "", 64)
    selected_kind = _clean_text(raw.get("selected_kind") or "", 24)
    intent_text = _clean_text(raw.get("intent") or "", 240)

    clean_prims: list[dict[str, Any]] = []
    raw_prims = raw.get("primitives")
    if isinstance(raw_prims, Sequence) and not isinstance(raw_prims, (str, bytes)):
        for item in raw_prims[:MAX_CONTEXT_PRIMITIVES]:
            if not isinstance(item, Mapping):
                continue
            kind = str(item.get("kind") or "").strip().lower()
            if kind not in ALLOWED_PRIMITIVE_KINDS:
                continue
            pid = _clean_text(item.get("id") or "", 64)
            if not pid:
                continue
            lock_val = str(item.get("lock") or "editable").strip().lower()
            if lock_val not in ALLOWED_LOCK_LEVELS:
                lock_val = "editable"
            entry: dict[str, Any] = {
                "id": pid,
                "kind": kind,
                "floor_id": _clean_text(item.get("floor_id") or active_floor_id, 16) or active_floor_id,
                "lock": lock_val,
            }
            if kind == "wall":
                entry["x1"] = _finite_float(item.get("x1"), 0.0)
                entry["y1"] = _finite_float(item.get("y1"), 0.0)
                entry["x2"] = _finite_float(item.get("x2"), 0.0)
                entry["y2"] = _finite_float(item.get("y2"), 0.0)
                entry["thickness_cm"] = _finite_float(item.get("thickness_cm"), 30.0, lo=5.0, hi=400.0)
                entry["height_cm"] = _finite_float(item.get("height_cm"), floor_height_cm, lo=10.0, hi=5000.0)
            else:
                entry["x"] = _finite_float(item.get("x"), 0.0)
                entry["y"] = _finite_float(item.get("y"), 0.0)
                for key, default_val, lo_v, hi_v in (
                    ("width_cm", 160.0, 10.0, 8000.0),
                    ("depth_cm", 80.0, 10.0, 8000.0),
                    ("height_cm", 120.0, 10.0, 5000.0),
                    ("radius_cm", 40.0, 5.0, 2000.0),
                    ("angle_deg", 0.0, -360.0, 360.0),
                    ("yaw_deg", 0.0, -360.0, 360.0),
                    ("z_cm", 0.0, -5000.0, 5000.0),
                    ("intensity_cd", 320.0, 1.0, 100000.0),
                    ("sill_cm", 100.0, 0.0, 2000.0),
                    ("sill_height_cm", 100.0, 0.0, 2000.0),
                    ("steps", 8.0, 2.0, 64.0),
                ):
                    if key in item and item.get(key) is not None:
                        entry[key] = _finite_float(item.get(key), default_val, lo=lo_v, hi=hi_v)
                for str_opt in ("style", "shape"):
                    if item.get(str_opt):
                        entry[str_opt] = _clean_text(item.get(str_opt), 32)
            if item.get("name"):
                entry["name"] = _clean_text(item.get("name"), 64)
            if item.get("note"):
                entry["note"] = _clean_text(item.get("note"), 160)
            if item.get("tag"):
                entry["tag"] = _clean_text(item.get("tag"), 48)
            if item.get("color_hex"):
                entry["color_hex"] = _clean_hex(item.get("color_hex"))
            raw_sm = str(item.get("shape_mode") or "").strip().lower()
            if raw_sm in ("rect", "circle", "polyline", "polygon"):
                entry["shape_mode"] = raw_sm
            if isinstance(item.get("points"), Sequence) and not isinstance(item.get("points"), (str, bytes)):
                clean_pts = []
                for pt in list(item["points"])[:60]:
                    if isinstance(pt, Sequence) and len(pt) >= 2:
                        clean_pts.append([_finite_float(pt[0], 0.0), _finite_float(pt[1], 0.0)])
                if clean_pts:
                    entry["points"] = clean_pts
            if "thickness_cm" in item and item.get("thickness_cm") is not None and kind != "wall":
                entry["thickness_cm"] = _finite_float(item.get("thickness_cm"), 50.0, lo=10.0, hi=400.0)
            if "link_vertical" in item:
                entry["link_vertical"] = bool(item.get("link_vertical"))
            if "no_merge" in item:
                entry["no_merge"] = bool(item.get("no_merge"))
            uid = valid_entity_uid(item.get("entity_uid"))
            if uid and kind in ("custom", "cover"):
                entry["entity_uid"] = uid
                entry["entity_primary"] = item.get("entity_primary") is True
            clean_prims.append(entry)

    clean_zones: list[dict[str, Any]] = []
    raw_zones = raw.get("zones")
    if isinstance(raw_zones, Sequence) and not isinstance(raw_zones, (str, bytes)):
        for z in raw_zones[:MAX_CONTEXT_ZONES]:
            if not isinstance(z, Mapping):
                continue
            clean_zones.append(
                {
                    "id": _clean_text(z.get("id") or _new_id("z"), 64),
                    "floor_id": _clean_text(z.get("floor_id") or active_floor_id, 16) or active_floor_id,
                    "x": _finite_float(z.get("x"), 0.0),
                    "y": _finite_float(z.get("y"), 0.0),
                    "w": _finite_float(z.get("w"), 400.0, lo=40.0, hi=20000.0),
                    "h": _finite_float(z.get("h"), 400.0, lo=40.0, hi=20000.0),
                    "label": _clean_text(z.get("label") or "语义分区", 64),
                }
            )

    clean_labels: list[dict[str, Any]] = []
    raw_labels = raw.get("labels")
    if isinstance(raw_labels, Sequence) and not isinstance(raw_labels, (str, bytes)):
        for lb in raw_labels[:MAX_CONTEXT_LABELS]:
            if not isinstance(lb, Mapping):
                continue
            clean_labels.append(
                {
                    "id": _clean_text(lb.get("id") or _new_id("lb"), 64),
                    "floor_id": _clean_text(lb.get("floor_id") or active_floor_id, 16) or active_floor_id,
                    "x": _finite_float(lb.get("x"), 0.0),
                    "y": _finite_float(lb.get("y"), 0.0),
                    "text": _clean_text(lb.get("text") or "", 80),
                }
            )

    clean_strokes: list[dict[str, Any]] = []
    raw_strokes = raw.get("strokes")
    if isinstance(raw_strokes, Sequence) and not isinstance(raw_strokes, (str, bytes)):
        for st in raw_strokes[:64]:
            if not isinstance(st, Mapping):
                continue
            bbox_raw = st.get("bbox_cm")
            bbox_clean: list[float] | None = None
            if isinstance(bbox_raw, Sequence) and not isinstance(bbox_raw, (str, bytes)) and len(bbox_raw) >= 4:
                bbox_clean = [_finite_float(bbox_raw[i], 0.0) for i in range(4)]
            elif isinstance(st.get("points"), Sequence) and not isinstance(st.get("points"), (str, bytes)):
                pts = [pt for pt in st["points"] if isinstance(pt, Sequence) and len(pt) >= 2]
                if pts:
                    xs = [_finite_float(pt[0], 0.0) for pt in pts]
                    ys = [_finite_float(pt[1], 0.0) for pt in pts]
                    bbox_clean = [min(xs), min(ys), max(xs), max(ys)]
            st_entry: dict[str, Any] = {
                "id": _clean_text(st.get("id") or _new_id("st"), 64),
                "floor_id": _clean_text(st.get("floor_id") or active_floor_id, 16) or active_floor_id,
                "role": _clean_text(st.get("role") or "silhouette", 24),
                "label": _clean_text(st.get("label") or "", 80),
                "color_hex": _clean_hex(st.get("color_hex"), "#22d3ee"),
            }
            if st.get("height_cm") is not None:
                st_entry["height_cm"] = _finite_float(st.get("height_cm"), 200.0, lo=10.0, hi=5000.0)
            if bbox_clean is not None:
                st_entry["bbox_cm"] = bbox_clean
            clean_strokes.append(st_entry)

    raw_origin = raw.get("origin_cm")
    origin_cm: list[float] = [0.0, 0.0, 0.0]
    if isinstance(raw_origin, Sequence) and not isinstance(raw_origin, (str, bytes)) and len(raw_origin) == 3:
        origin_cm = [_finite_float(raw_origin[i], 0.0) for i in range(3)]

    return {
        "allow_edit": allow_edit,
        **({"proposal_mode": True} if raw.get("proposal_mode") is True else {}),
        "mode": mode,
        "grid_cm": grid_cm,
        "world_width_cm": world_w,
        "world_depth_cm": world_d,
        "origin_cm": origin_cm,
        "active_floor_id": active_floor_id,
        "floor_height_cm": floor_height_cm,
        "selected_id": selected_id,
        "selected_kind": selected_kind,
        "intent": intent_text,
        "primitives": clean_prims,
        "strokes": clean_strokes,
        "zones": clean_zones,
        "labels": clean_labels,
        "floors": (
            [
                {
                    "id": _clean_text(fl.get("id") or "F1", 16) or "F1",
                    "elevation_cm": _finite_float(fl.get("elevation_cm"), 0.0, lo=-5000.0, hi=20000.0),
                    "height_cm": _finite_float(fl.get("height_cm"), floor_height_cm, lo=100.0, hi=5000.0),
                }
                for fl in (raw.get("floors") or [])[:8]
                if isinstance(fl, Mapping)
            ]
            if isinstance(raw.get("floors"), Sequence) and not isinstance(raw.get("floors"), (str, bytes))
            else []
        ),
    }


def _normalize_primitive_payload(raw_prim: Mapping[str, Any], ctx: Mapping[str, Any]) -> dict[str, Any] | None:
    """将 AI 提议的单个图元对象标准化为 studio.js 可直接渲染与编译的精确字段结构。"""
    kind = str(raw_prim.get("kind") or "").strip().lower()
    if kind not in ALLOWED_PRIMITIVE_KINDS:
        return None
    floor_id = _clean_text(raw_prim.get("floor_id") or ctx.get("active_floor_id") or "F1", 16) or "F1"
    floor_h = _finite_float(ctx.get("floor_height_cm"), 360.0, lo=100.0, hi=5000.0)
    pid = _clean_text(raw_prim.get("id") or _new_id(kind[:3]), 64)
    lock_val = str(raw_prim.get("lock") or "editable").strip().lower()
    if lock_val not in ALLOWED_LOCK_LEVELS:
        lock_val = "editable"

    out: dict[str, Any] = {
        "id": pid,
        "kind": kind,
        "floor_id": floor_id,
        "lock": lock_val,
    }
    if ctx.get("proposal_mode") and (uid := valid_entity_uid(raw_prim.get("entity_uid"))):
        out["entity_uid"] = uid
    if raw_prim.get("tag"):
        out["tag"] = _clean_text(raw_prim.get("tag"), 48)
    if raw_prim.get("name"):
        out["name"] = _clean_text(raw_prim.get("name"), 64)
    if raw_prim.get("note"):
        out["note"] = _clean_text(raw_prim.get("note"), 160)

    if kind == "wall":
        x1 = _finite_float(raw_prim.get("x1"), -400.0)
        y1 = _finite_float(raw_prim.get("y1"), 0.0)
        x2 = _finite_float(raw_prim.get("x2"), 400.0)
        y2 = _finite_float(raw_prim.get("y2"), 0.0)
        if math.hypot(x2 - x1, y2 - y1) < 10.0:
            x2 = x1 + 400.0
        out.update(
            {
                "x1": x1,
                "y1": y1,
                "x2": x2,
                "y2": y2,
                "thickness_cm": _finite_float(raw_prim.get("thickness_cm"), 30.0, lo=10.0, hi=400.0),
                "height_cm": _finite_float(raw_prim.get("height_cm"), floor_h, lo=40.0, hi=5000.0),
            }
        )
    elif kind == "door":
        out.update(
            {
                "x": _finite_float(raw_prim.get("x"), 0.0),
                "y": _finite_float(raw_prim.get("y"), 0.0),
                "width_cm": _finite_float(raw_prim.get("width_cm"), 220.0, lo=60.0, hi=1000.0),
                "height_cm": _finite_float(raw_prim.get("height_cm"), 260.0, lo=120.0, hi=800.0),
                "angle_deg": _finite_float(raw_prim.get("angle_deg"), 0.0, lo=-360.0, hi=360.0),
            }
        )
    elif kind == "window":
        out.update(
            {
                "x": _finite_float(raw_prim.get("x"), 0.0),
                "y": _finite_float(raw_prim.get("y"), 0.0),
                "width_cm": _finite_float(raw_prim.get("width_cm"), 200.0, lo=50.0, hi=1200.0),
                "height_cm": _finite_float(raw_prim.get("height_cm"), 140.0, lo=40.0, hi=600.0),
                "sill_cm": _finite_float(raw_prim.get("sill_cm"), 100.0, lo=0.0, hi=600.0),
                "angle_deg": _finite_float(raw_prim.get("angle_deg"), 0.0, lo=-360.0, hi=360.0),
            }
        )
    elif kind == "pillar":
        shape = "cube" if str(raw_prim.get("shape") or "").lower() == "cube" else "cylinder"
        out.update(
            {
                "x": _finite_float(raw_prim.get("x"), 0.0),
                "y": _finite_float(raw_prim.get("y"), 0.0),
                "radius_cm": _finite_float(raw_prim.get("radius_cm"), 40.0, lo=10.0, hi=500.0),
                "height_cm": _finite_float(raw_prim.get("height_cm"), floor_h, lo=40.0, hi=5000.0),
                "shape": shape,
            }
        )
    elif kind == "cover":
        cov_sm = str(raw_prim.get("shape_mode") or "rect").strip().lower()
        out.update(
            {
                "x": _finite_float(raw_prim.get("x"), 0.0),
                "y": _finite_float(raw_prim.get("y"), 0.0),
                "width_cm": _finite_float(raw_prim.get("width_cm"), 180.0, lo=20.0, hi=4000.0),
                "depth_cm": _finite_float(raw_prim.get("depth_cm"), 60.0, lo=20.0, hi=4000.0),
                "height_cm": _finite_float(raw_prim.get("height_cm"), 115.0, lo=20.0, hi=2000.0),
                "angle_deg": _finite_float(raw_prim.get("angle_deg"), 0.0, lo=-360.0, hi=360.0),
                "name": _clean_text(raw_prim.get("name") or "战术掩体", 64),
                "color_hex": _clean_hex(raw_prim.get("color_hex"), "#10b981"),
            }
        )
        if cov_sm == "circle":
            out["shape_mode"] = "circle"
        if "z_cm" in raw_prim and raw_prim.get("z_cm") is not None:
            out["z_cm"] = _finite_float(raw_prim.get("z_cm"), 0.0, lo=-5000.0, hi=5000.0)
        if "link_vertical" in raw_prim:
            out["link_vertical"] = bool(raw_prim.get("link_vertical"))
        if "no_merge" in raw_prim:
            out["no_merge"] = bool(raw_prim.get("no_merge"))
    elif kind == "stair":
        out.update(
            {
                "x": _finite_float(raw_prim.get("x"), 0.0),
                "y": _finite_float(raw_prim.get("y"), 0.0),
                "width_cm": _finite_float(raw_prim.get("width_cm"), 160.0, lo=60.0, hi=1200.0),
                "depth_cm": _finite_float(raw_prim.get("depth_cm"), 360.0, lo=80.0, hi=2400.0),
                "height_cm": _finite_float(raw_prim.get("height_cm"), floor_h, lo=40.0, hi=5000.0),
                "angle_deg": _finite_float(raw_prim.get("angle_deg"), 0.0, lo=-360.0, hi=360.0),
                "style": "spiral" if str(raw_prim.get("style") or "").lower() == "spiral" else "straight",
                "steps": int(_finite_float(raw_prim.get("steps"), 14, lo=3, hi=48)),
            }
        )
    elif kind == "opening":
        out.update(
            {
                "x": _finite_float(raw_prim.get("x"), 0.0),
                "y": _finite_float(raw_prim.get("y"), 0.0),
                "width_cm": _finite_float(raw_prim.get("width_cm"), 320.0, lo=60.0, hi=4000.0),
                "depth_cm": _finite_float(raw_prim.get("depth_cm"), 320.0, lo=60.0, hi=4000.0),
                "angle_deg": _finite_float(raw_prim.get("angle_deg"), 0.0, lo=-360.0, hi=360.0),
            }
        )
    elif kind == "light":
        out.update(
            {
                "x": _finite_float(raw_prim.get("x"), 0.0),
                "y": _finite_float(raw_prim.get("y"), 0.0),
                "z_cm": _finite_float(raw_prim.get("z_cm"), min(310.0, floor_h - 40.0), lo=-5000.0, hi=5000.0),
                "intensity_cd": _finite_float(raw_prim.get("intensity_cd"), 320.0, lo=10.0, hi=50000.0),
                "color_hex": _clean_hex(raw_prim.get("color_hex"), "#38bdf8"),
            }
        )
    elif kind == "spawn":
        out.update(
            {
                "x": _finite_float(raw_prim.get("x"), 0.0),
                "y": _finite_float(raw_prim.get("y"), -300.0),
                "z_cm": _finite_float(raw_prim.get("z_cm"), 100.0, lo=-5000.0, hi=5000.0),
                "yaw_deg": _finite_float(raw_prim.get("yaw_deg"), 0.0, lo=-360.0, hi=360.0),
            }
        )
    elif kind == "target":
        out.update(
            {
                "x": _finite_float(raw_prim.get("x"), 0.0),
                "y": _finite_float(raw_prim.get("y"), 300.0),
                "z_cm": _finite_float(raw_prim.get("z_cm"), 150.0, lo=-5000.0, hi=5000.0),
                "radius_cm": _finite_float(raw_prim.get("radius_cm"), 45.0, lo=15.0, hi=300.0),
            }
        )
    elif kind == "custom":
        cust_sm = str(raw_prim.get("shape_mode") or "rect").strip().lower()
        out.update(
            {
                "name": _clean_text(raw_prim.get("name") or "自定义白模", 64),
                "note": _clean_text(raw_prim.get("note") or "", 160),
                "x": _finite_float(raw_prim.get("x"), 0.0),
                "y": _finite_float(raw_prim.get("y"), 0.0),
                "z_cm": _finite_float(raw_prim.get("z_cm"), 0.0, lo=-5000.0, hi=5000.0),
                "width_cm": _finite_float(raw_prim.get("width_cm"), 200.0, lo=20.0, hi=4000.0),
                "depth_cm": _finite_float(raw_prim.get("depth_cm"), 140.0, lo=20.0, hi=4000.0),
                "height_cm": _finite_float(raw_prim.get("height_cm"), 120.0, lo=10.0, hi=3000.0),
                "angle_deg": _finite_float(raw_prim.get("angle_deg"), 0.0, lo=-360.0, hi=360.0),
                "color_hex": _clean_hex(raw_prim.get("color_hex"), "#f59e0b"),
            }
        )
        if cust_sm == "circle":
            out["shape_mode"] = "circle"
        if "link_vertical" in raw_prim:
            out["link_vertical"] = bool(raw_prim.get("link_vertical"))
        if "no_merge" in raw_prim:
            out["no_merge"] = bool(raw_prim.get("no_merge"))
    return out


def _resolve_target_ids(
    op: Mapping[str, Any],
    prim_by_id: Mapping[str, dict[str, Any]],
    ctx: Mapping[str, Any],
) -> list[str]:
    """解析操作目标图元 ID 集合：支持精确 id、ids 列表、selected 指代与按 kind 批量筛选。"""
    ids: list[str] = []
    if isinstance(op.get("ids"), Sequence) and not isinstance(op.get("ids"), (str, bytes)):
        for raw_id in op["ids"]:
            sid = str(raw_id or "").strip()
            if sid in prim_by_id and sid not in ids:
                ids.append(sid)
    if op.get("id"):
        sid = str(op.get("id")).strip()
        if sid in prim_by_id and sid not in ids:
            ids.append(sid)
    target = str(op.get("target") or "").strip().lower()
    if target == "selected":
        sel_id = str(ctx.get("selected_id") or "").strip()
        if sel_id in prim_by_id and sel_id not in ids:
            ids.append(sel_id)
    elif target == "all":
        for sid in prim_by_id:
            if sid not in ids:
                ids.append(sid)
    kind_filter = str(op.get("kind") or "").strip().lower()
    if not ids and kind_filter in ALLOWED_PRIMITIVE_KINDS:
        active_floor = str(ctx.get("active_floor_id") or "")
        for sid, prim in prim_by_id.items():
            if prim.get("kind") == kind_filter and (not active_floor or prim.get("floor_id") == active_floor):
                ids.append(sid)
    return ids


def _host_distance(wall, opening):
    if wall.get("floor_id") != opening.get("floor_id"):
        return math.inf
    dx, dy = wall["x2"] - wall["x1"], wall["y2"] - wall["y1"]
    x, y = opening["x"] - wall["x1"], opening["y"] - wall["y1"]
    length = math.hypot(dx, dy)
    if not length or not 0 <= x * dx + y * dy <= dx * dx + dy * dy:
        return math.inf
    distance = abs(x * dy - y * dx) / length
    return distance if distance <= max(65, wall.get("thickness_cm", 30)) else math.inf


def build_studio_proposal(studio_context: Mapping[str, Any], ops: Sequence[Mapping[str, Any]],
                          blocked_ops: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """按操作计数，按图元身份和变动前后的墙洞关系合并可接受单元。"""
    proposal_id = "prop_" + uuid.uuid4().hex[:8]
    before = {p["id"]: p for p in studio_context.get("primitives", [])}
    after = {key: dict(p) for key, p in before.items()}
    parents = list(range(len(ops)))
    by_id, by_uid = {}, {}
    details = []
    counts = dict(added=0, modified=0, removed=0, blocked=len(blocked_ops))
    kinds = {"wall": "墙体", "door": "门洞", "window": "窗洞", "cover": "掩体",
             "pillar": "柱子", "light": "灯光", "stair": "楼梯", "opening": "开洞",
             "spawn": "出生点", "target": "目标", "custom": "自定义块"}
    verbs = {"added": "新增", "modified": "修改", "removed": "删除"}

    def root(i):
        while parents[i] != i:
            parents[i] = parents[parents[i]]
            i = parents[i]
        return i

    def join(i, j):
        parents[root(i)] = root(j)

    for i, op in enumerate(ops):
        action = op["op"]
        category = ("added" if action.startswith("add_") else "removed"
                    if action in ("delete_primitive", "clear_primitives") else "modified")
        counts[category] += 1
        obj = op.get("primitive") or op.get("zone") or op.get("label") or {}
        tid = obj.get("id") or op.get("id")
        if action in ("add_zone", "add_label", "set_intent", "clear_primitives"):
            title = {"add_zone": "新增分区", "add_label": "新增标注",
                     "set_intent": "更新创作意图", "clear_primitives": "清空未锁定图元"}[action]
            name = obj.get("label") or obj.get("text") or op.get("intent") or op.get("floor_id")
            kind = ""
        else:
            p = after.setdefault(tid, {})
            p.update(obj)
            if tid:
                join(i, by_id.setdefault(tid, i))
            uid = op.get("entity_uid") or p.get("entity_uid")
            if uid:
                join(i, by_uid.setdefault(uid, i))
            kind = p.get("kind")
            if action == "update_primitive":
                p.update(op.get("fields", {}))
            if action == "move_primitive":
                for axis in "xy":
                    keys = [axis+"1", axis+"2"] if kind == "wall" else [axis]
                    center = sum(p.get(k, 0) for k in keys) / len(keys)
                    delta = op[axis] - center if axis in op else op.get("d"+axis, 0)
                    for key in keys:
                        p[key] = p.get(key, 0) + delta
            title = verbs[category] + kinds.get(kind, "图元")
            name = p.get("name") or tid
        details.append((category, tid, kind, title + (f" · {name[:40]}" if name else "")))

    for scene in (before, after):
        walls = [p for p in scene.values() if p.get("kind") == "wall"]
        for tid, opening in scene.items():
            if tid not in by_id or opening.get("kind") not in ("door", "window"):
                continue
            distance, host = min(((_host_distance(w, opening), w["id"]) for w in walls),
                                 default=(math.inf, None))
            if math.isfinite(distance) and host in by_id:
                join(by_id[tid], by_id[host])

    components = {}
    for i in range(len(ops)):
        components.setdefault(root(i), []).append(i)
    groups = []
    for indices in components.values():
        main = next((i for i in indices if details[i][2] == "wall"), indices[0])
        category, _, kind, label = details[main]
        if len(indices) > 1:
            if kind == "wall" and any(details[i][2] in ("door", "window") for i in indices):
                label = "墙体与关联门窗"
            label += f" ({len(indices)}项)"
        groups.append({
            "group_id": f"{proposal_id}_g{indices[0]}", "category": category,
            "label": label, "summary": "、".join(details[i][3] for i in indices[:3]),
            "op_indices": indices, "locked_guard": False,
            "target_ids": list(dict.fromkeys(details[i][1] for i in indices if details[i][1])),
        })
    blocked = []
    for item in blocked_ops:
        tid = item.get("id") or item.get("target_id") or ""
        blocked.append({"op": item["op"], "target_id": tid,
                        "label": before.get(tid, {}).get("name") or tid,
                        "reason": item.get("reason") or "图元已锁定"})
    return dict(proposal_id=proposal_id, counts=counts, groups=groups, blocked=blocked)


def _kit_target(ctx, target_id):
    return next((e for e in cluster_semantic_entities(ctx) if target_id in e["member_ids"]), None)


def _kit_size(entity):
    # Canvas Y maps to UE X. Both the mock and the validator use the fused envelope.
    return (entity["max_y"] - entity["min_y"], entity["max_x"] - entity["min_x"], entity["height_cm"])


def _power_station(entity):
    x, y, h = _kit_size(entity)
    d = min(x, y)
    return dict(version=1, entity_uid=entity["entity_uid"], parts=[
        dict(part_id="base", shape="box", role="废弃科幻能源站基座",
             size=[.94*x, .94*y, .2*h], location=[0, 0, .1*h],
             material=dict(color="#484039", metallic=.8, roughness=.85)),
        dict(part_id="core", shape="cylinder", parent="base", role="发光核心",
             size=[.32*d, .32*d, .75*h], location=[0, 0, .475*h],
             material=dict(color="#176c87", emissive="#17ceff", emissive_strength=4),
             light=dict(intensity=240, radius=1.5*d)),
        dict(part_id="fin", shape="box", parent="base", role="散热鳍片",
             size=[.16*d, .035*d, .55*h], location=[.33*d, 0, .375*h],
             material=dict(color="#904e30", metallic=.85, roughness=.68),
             array=dict(type="radial", count=8)),
    ])


def _sculpt_blueprint(uid, size, style, prompt):
    keywords = (("wasteland", "废土"), ("cyber", "赛博", "霓虹"),
                ("scifi", "科幻", "能源站"), ("industrial", "工业"))
    theme = next((words[0] for text in (style, prompt) for words in keywords
                  if any(word in text.lower() for word in words)), "scifi")
    parts = []
    centers = {}

    def add(pid, role, shape, center, scale, color, glow=None):
        material = dict(color=color, metallic=.72, roughness=.8 if theme == "wasteland" else .35)
        part = dict(part_id=pid, role=role, shape=shape, material=material,
                    location=[v*d for v, d in zip(center, size)],
                    size=[v*d for v, d in zip(scale, size)])
        centers[pid] = part["location"]
        if pid != "base":
            parent = "housing" if pid.startswith("rib") else {"lid": "tank", "cap": "reactor"}.get(pid, "base")
            part["parent"] = parent
            part["location"] = [v - origin for v, origin in zip(centers[pid], centers[parent])]
        if glow:
            material.update(emissive=glow, emissive_strength=4)
            part["light"] = dict(intensity=180, radius=min(size[:2])*1.3)
        parts.append(part)

    add("base", "承重底座", "box", (0, 0, .08), (1, 1, .16), "#38383E")
    if theme == "scifi":
        add("reactor", "科幻能源核心", "cylinder", (0, 0, .53), (.54, .54, .74), "#134257", "#16DEFF")
        add("cap", "磁约束顶盖", "cylinder", (0, 0, .95), (.76, .76, .1), "#B5D7EA")
    elif theme == "cyber":
        for i, offset in enumerate((-.34, 0, .34)):
            add("blade"+str(i), "赛博霓虹光柱", "box", (offset, 0, .58), (.17, .62, .84),
                "#301546", "#FF16B9" if i != 1 else "#25FFF3")
    elif theme == "wasteland":
        add("tank", "废土锈蚀储罐", "cylinder", (-.16, 0, .47), (.6, .8, .62), "#984C26")
        add("stack", "排气烟囱", "cylinder", (.31, 0, .58), (.22, .28, .84), "#534133")
        add("lid", "铆接罐盖", "box", (-.16, 0, .82), (.64, .84, .08), "#BC7939")
    else:
        add("housing", "工业机箱", "box", (0, 0, .49), (.92, .86, .66), "#656D70")
        for i in range(5):
            add("rib"+str(i), "警示散热片", "box", ((i-2)*.18, 0, .91), (.09, .8, .18), "#EDAC23")
    return dict(version=1, entity_uid=uid, parts=parts)


def build_sculpt_patch(body, *, propose_sculpt=None):
    from .sculpt_preview import build_sculpt_preview
    from .studio import StudioValidationError, compile_sketch_specs, kit_world_frame
    from .ueh_kit import compile_kit_blueprint

    uid = valid_entity_uid(body.get("entity_uid"))
    if not uid:
        raise StudioValidationError("Invalid entity_uid", code="INVALID_UID")
    raw_pm = body.get("proposal_mode", True)
    if type(raw_pm) is not bool or raw_pm is False:
        raise StudioValidationError("Sculpt requires proposal_mode=True", code="INVALID_PROPOSAL_MODE")
    specs = compile_sketch_specs(body)
    ctx = specs["sketch"]
    members = [p for p in ctx["primitives"] if p["entity_uid"] == uid]
    if not members:
        raise StudioValidationError("Unknown target", code="NOT_FOUND")
    entity = next((e for e in cluster_semantic_entities(ctx) if e["entity_uid"] == uid), None)
    if not entity:
        raise StudioValidationError("Expected a custom or cover entity", code="INVALID_TARGET")
    if any(p.get("lock") == "locked" for p in members):
        raise StudioValidationError("目标实体已锁定", code="TARGET_LOCKED")
    host = next((p for p in members if "kit_blueprint" in p), members[0])
    size, anchor = kit_world_frame(ctx, entity, host)
    style, prompt = body.get("style", ""), body.get("prompt", "")
    generator = body.get("generator", "template")
    if generator == "template":
        blueprint = _sculpt_blueprint(uid, size, str(style), str(prompt))
        generation = dict(generator="template", attempts=0)
    elif generator == "model" and propose_sculpt:
        blueprint, generation = propose_sculpt(uid=uid, size=size, style=style, prompt=prompt,
                                              current=host.get("kit_blueprint"))
    else:
        raise StudioValidationError("请选择本地模板或工作台模型。", code="INVALID_SCULPT_GENERATOR")
    compiled = compile_kit_blueprint(blueprint, target_entity_uid=uid, envelope=size, anchor=anchor)
    for p in ctx["primitives"] + ctx["strokes"]:
        if p.get("entity_uid") != uid:
            p["lock"] = "locked"
    ctx["proposal_mode"] = True
    op = dict(op="update_primitive", id=host["id"], fields=dict(kit_blueprint=blueprint))
    patch = validate_and_filter_studio_ops([op], ctx)
    if patch["ops"] != [op]:
        raise StudioValidationError("Sculpt validation failed", code="INVALID_SCULPT",
                                    details={"blocked": patch["blocked_ops"]})
    patch.update(generation=generation, target_entity_uid=uid, member_ids=entity["member_ids"], envelope=size,
                 anchor=anchor, lock=entity["lock"], current_kit_blueprint=host.get("kit_blueprint"),
                 preview_geometry=build_sculpt_preview(specs, compiled, members, anchor))
    if len(entity["member_ids"]) > 1:
        patch["proposal"]["groups"][0]["label"] += f" · 整组精修 {len(entity['member_ids'])} 个图元"
    return patch


def validate_and_filter_studio_ops(
    raw_ops: Sequence[Mapping[str, Any]],
    studio_context: Mapping[str, Any],
) -> dict[str, Any]:
    """校验 AI 提议的画板操作列表并执行三级结构锁（`locked`）拦截算法。

    算法步骤：
    1. 为当前画板快照中的图元建立 `id -> prim` 哈希索引，同时维护动态副本以支持单轮连续引用。
    2. 逐条检查操作类型是否在 `ALLOWED_STUDIO_OP_TYPES` 白名单内，限制单轮最多 `MAX_OPS_PER_TURN` 条。
    3. 对于移动/修改/删除目标，若命中 `lock == "locked"` 图元，则跳过该目标并记入 `blocked_ops`；
       `clear_primitives` 默认只清理未锁定图元，并汇报受锁保护保留下来的数量。
    4. 返回 `{ops, blocked_ops, applied_count, blocked_count, summary}` 结构化补丁对象。
    """
    prim_by_id: dict[str, dict[str, Any]] = {
        str(p["id"]): copy.deepcopy(p)
        for p in (studio_context.get("primitives") or [])
        if isinstance(p, Mapping) and p.get("id")
    }
    applied_ops: list[dict[str, Any]] = []
    blocked_ops: list[dict[str, Any]] = []
    desc_parts: list[str] = []

    def accept_kit(action, candidate, blueprint):
        from .ueh_kit import StudioValidationError, compile_kit_blueprint
        from .ueh_kit.spec import OWNERSHIP, fail

        tid = candidate["id"]
        scene = dict(studio_context, primitives=list({**prim_by_id, tid: candidate}.values()))
        entity = _kit_target(scene, tid)
        try:
            if not entity or (action == "add_primitive" and (
                tid in prim_by_id or len(entity["member_ids"]) != 1 or
                any(p.get("entity_uid") == candidate.get("entity_uid") for p in prim_by_id.values()
                    if p.get("entity_uid"))
            )):
                fail(OWNERSHIP, "primitive.id", None, tid, "custom or cover",
                     "Update an existing semantic block or add a distinct one")
            from .studio import kit_world_frame
            size = kit_world_frame(scene, entity, candidate)[0] if "origin_cm" in scene else _kit_size(entity)
            compile_kit_blueprint(blueprint, target_entity_uid=entity["entity_uid"], envelope=size)
        except StudioValidationError as exc:
            blocked_ops.append(dict(op=action, id=tid, reason=str(exc), code=exc.code, details=exc.details))
            return False
        return True

    initially_locked = {tid for tid, p in prim_by_id.items() if p.get("lock") == "locked"}
    for raw_op in list(raw_ops)[:MAX_OPS_PER_TURN]:
        if not isinstance(raw_op, Mapping):
            continue
        op_type = str(raw_op.get("op") or raw_op.get("type") or "").strip().lower()
        if op_type not in ALLOWED_STUDIO_OP_TYPES:
            continue

        if op_type == "add_primitive":
            prim_src = raw_op.get("primitive") if isinstance(raw_op.get("primitive"), Mapping) else raw_op
            norm = _normalize_primitive_payload(prim_src, studio_context)
            if norm is None:
                continue
            if prim_by_id.get(norm["id"], {}).get("lock") == "locked" or norm["id"] in initially_locked:
                blocked_ops.append(dict(op=op_type, id=norm["id"], reason="禁止覆盖锁定图元"))
                continue
            if "kit_blueprint" in prim_src:
                if uid := valid_entity_uid(prim_src.get("entity_uid")):
                    norm["entity_uid"] = uid
                if not accept_kit(op_type, norm, prim_src["kit_blueprint"]):
                    continue
                norm["kit_blueprint"] = copy.deepcopy(prim_src["kit_blueprint"])
            prim_by_id[norm["id"]] = copy.deepcopy(norm)
            applied_ops.append({"op": "add_primitive", "primitive": norm})
            desc_parts.append(f"新增 {norm.get('name') or norm['kind']}({norm['id']})")

        elif op_type == "move_primitive":
            target_ids = _resolve_target_ids(raw_op, prim_by_id, studio_context)
            dx = _finite_float(raw_op.get("dx"), 0.0, lo=-10000.0, hi=10000.0)
            dy = _finite_float(raw_op.get("dy"), 0.0, lo=-10000.0, hi=10000.0)
            has_abs = "x" in raw_op or "y" in raw_op
            abs_x = _finite_float(raw_op.get("x"), 0.0) if "x" in raw_op else None
            abs_y = _finite_float(raw_op.get("y"), 0.0) if "y" in raw_op else None
            for tid in target_ids:
                prim = prim_by_id[tid]
                if prim.get("lock") == "locked" or tid in initially_locked:
                    blocked_ops.append(
                        {"op": "move_primitive", "id": tid, "reason": "目标图元已设为 locked 锁定保护，禁止移动"}
                    )
                    continue
                move_cmd: dict[str, Any] = {"op": "move_primitive", "id": tid}
                if has_abs:
                    if abs_x is not None:
                        move_cmd["x"] = abs_x
                    if abs_y is not None:
                        move_cmd["y"] = abs_y
                else:
                    move_cmd["dx"] = dx
                    move_cmd["dy"] = dy
                applied_ops.append(move_cmd)
                desc_parts.append(f"移动 {tid}")

        elif op_type == "update_primitive":
            target_ids = _resolve_target_ids(raw_op, prim_by_id, studio_context)
            raw_fields = raw_op.get("fields") if isinstance(raw_op.get("fields"), Mapping) else raw_op
            safe_fields: dict[str, Any] = {}
            for num_k, lo_v, hi_v in (
                ("width_cm", 10.0, 8000.0),
                ("depth_cm", 10.0, 8000.0),
                ("height_cm", 10.0, 5000.0),
                ("thickness_cm", 10.0, 400.0),
                ("radius_cm", 5.0, 2000.0),
                ("angle_deg", -360.0, 360.0),
                ("z_cm", -5000.0, 5000.0),
                ("scale_factor", 0.2, 5.0),
                ("intensity_cd", 10.0, 100000.0),
            ):
                if num_k in raw_fields and raw_fields.get(num_k) is not None:
                    safe_fields[num_k] = _finite_float(raw_fields.get(num_k), 100.0, lo=lo_v, hi=hi_v)
            if raw_fields.get("name"):
                safe_fields["name"] = _clean_text(raw_fields.get("name"), 64)
            if raw_fields.get("note") is not None:
                safe_fields["note"] = _clean_text(raw_fields.get("note"), 160)
            if raw_fields.get("color_hex"):
                safe_fields["color_hex"] = _clean_hex(raw_fields.get("color_hex"))
            if "link_vertical" in raw_fields:
                safe_fields["link_vertical"] = bool(raw_fields.get("link_vertical"))
            if "no_merge" in raw_fields:
                safe_fields["no_merge"] = bool(raw_fields.get("no_merge"))
            raw_sm_u = str(raw_fields.get("shape_mode") or "").strip().lower()
            if raw_sm_u in ("rect", "circle"):
                safe_fields["shape_mode"] = raw_sm_u
            if "kit_blueprint" in raw_fields:
                safe_fields["kit_blueprint"] = raw_fields["kit_blueprint"]
            if not safe_fields:
                continue
            for tid in target_ids:
                prim = prim_by_id[tid]
                if prim.get("lock") == "locked" or tid in initially_locked:
                    blocked_ops.append(
                        {"op": "update_primitive", "id": tid, "reason": "目标图元已设为 locked 锁定保护，禁止修改属性"}
                    )
                    continue
                if "kit_blueprint" in safe_fields and not accept_kit(
                    op_type, {**prim, **safe_fields}, safe_fields["kit_blueprint"]
                ):
                    continue
                prim.update(safe_fields)
                applied_ops.append({"op": "update_primitive", "id": tid, "fields": copy.deepcopy(safe_fields)})
                desc_parts.append(f"调整 {tid}")

        elif op_type == "delete_primitive":
            target_ids = _resolve_target_ids(raw_op, prim_by_id, studio_context)
            for tid in target_ids:
                prim = prim_by_id[tid]
                if prim.get("lock") == "locked" or tid in initially_locked:
                    blocked_ops.append(
                        {"op": "delete_primitive", "id": tid, "reason": "目标图元已设为 locked 锁定保护，禁止删除"}
                    )
                    continue
                prim_by_id.pop(tid, None)
                applied_ops.append({"op": "delete_primitive", "id": tid})
                desc_parts.append(f"删除 {tid}")

        elif op_type == "set_lock":
            lock_level = str(raw_op.get("lock") or "locked").strip().lower()
            if lock_level not in ALLOWED_LOCK_LEVELS:
                continue
            target_ids = _resolve_target_ids(raw_op, prim_by_id, studio_context)
            for tid in target_ids:
                if studio_context.get("proposal_mode") and prim_by_id[tid].get("lock") == "locked":
                    blocked_ops.append(dict(op=op_type, id=tid, reason="禁止更改锁定图元"))
                    continue
                prim_by_id[tid]["lock"] = lock_level
                applied_ops.append({"op": "set_lock", "id": tid, "lock": lock_level})
                desc_parts.append(f"锁定状态 {tid} -> {lock_level}")

        elif op_type == "add_zone":
            z_src = raw_op.get("zone") if isinstance(raw_op.get("zone"), Mapping) else raw_op
            zone_obj = {
                "id": _clean_text(z_src.get("id") or _new_id("z"), 64),
                "floor_id": _clean_text(z_src.get("floor_id") or studio_context.get("active_floor_id") or "F1", 16),
                "x": _finite_float(z_src.get("x"), -300.0),
                "y": _finite_float(z_src.get("y"), -300.0),
                "w": _finite_float(z_src.get("w"), 600.0, lo=60.0, hi=20000.0),
                "h": _finite_float(z_src.get("h"), 600.0, lo=60.0, hi=20000.0),
                "color_hex": _clean_hex(z_src.get("color_hex"), "#38bdf8"),
                "label": _clean_text(z_src.get("label") or "AI 语义分区", 64),
            }
            applied_ops.append({"op": "add_zone", "zone": zone_obj})
            desc_parts.append(f"新增分区「{zone_obj['label']}」")

        elif op_type == "add_label":
            lb_src = raw_op.get("label") if isinstance(raw_op.get("label"), Mapping) else raw_op
            label_text = _clean_text(lb_src.get("text") or "AI 场景标注", 80)
            if not label_text:
                continue
            label_obj = {
                "id": _clean_text(lb_src.get("id") or _new_id("lb"), 64),
                "floor_id": _clean_text(lb_src.get("floor_id") or studio_context.get("active_floor_id") or "F1", 16),
                "x": _finite_float(lb_src.get("x"), 0.0),
                "y": _finite_float(lb_src.get("y"), 0.0),
                "text": label_text,
            }
            applied_ops.append({"op": "add_label", "label": label_obj})
            desc_parts.append(f"新增标注「{label_text}」")

        elif op_type == "set_intent":
            intent_val = _clean_text(raw_op.get("intent") or "", 240)
            if intent_val:
                applied_ops.append({"op": "set_intent", "intent": intent_val})
                desc_parts.append("更新创作意图")

        elif op_type == "clear_primitives":
            preserve_locked = bool(studio_context.get("proposal_mode") or raw_op.get("preserve_locked", True))
            target_fl = _clean_text(raw_op.get("floor_id") or studio_context.get("active_floor_id") or "F1", 16)
            locked_ids = [
                sid
                for sid, p in prim_by_id.items()
                if p.get("lock") == "locked" and str(p.get("floor_id") or target_fl) == target_fl
            ]
            if (preserve_locked or studio_context.get("proposal_mode")) and locked_ids:
                for sid in locked_ids:
                    blocked_ops.append(
                        {"op": "clear_primitives", "id": sid, "reason": "受 locked 锁定保护，清空时自动保留"}
                    )
            applied_ops.append(
                {
                    "op": "clear_primitives",
                    "floor_id": target_fl,
                    "preserve_locked": True,
                }
            )
            desc_parts.append("清空当前层未锁定图元")

    summary_head = f"已生成 {len(applied_ops)} 项画板改动"
    if any(item.get("code") for item in blocked_ops):
        summary_head += "（校验拦截 " + "、".join(item.get("code", "locked") for item in blocked_ops) + "）"
    elif blocked_ops:
        summary_head += f"（{len(blocked_ops)} 项受 locked 结构锁保护已拦截）"
    if desc_parts:
        preview = "、".join(desc_parts[:6])
        if len(desc_parts) > 6:
            preview += f" 等共 {len(desc_parts)} 项"
        summary = f"{summary_head}：{preview}"
    else:
        summary = summary_head

    patch = {
        "ops": applied_ops,
        "blocked_ops": blocked_ops,
        "applied_count": len(applied_ops),
        "blocked_count": len(blocked_ops),
        "summary": summary,
    }
    if studio_context.get("proposal_mode"):
        patch["proposal_mode"] = True
        patch["proposal"] = build_studio_proposal(studio_context, applied_ops, blocked_ops)
    return patch


def build_studio_collab_system_appendix(studio_context: Mapping[str, Any]) -> str:
    """为真实 LLM（如 DeepSeek / OpenAI / Gemini）生成完整画板语义包络上下文、UE5 精细化建模指令与可选 `studio_ops` 协议。

    算法与关键保证：
    1. 完整保留每个图元的尺寸、语义名、设计备注、自由画笔标签、语义分区与文字标注；
    2. 为每个同层融合后的语义实体自动换算 UE5 精确世界坐标包络 `bbox_ue_cm`
       （`ue_x = ox + canvas_y`, `ue_y = oy + canvas_x`, `ue_z = oz + floor_elevation + z_cm`），
       并注入 `build_semantic_entities_prompt_section(...)` 自由建模包络指引，杜绝大模型只摆粗糙单一白模；
    3. 仅追加在 system prompt 尾部，完全不修改 4 元工具 Schema，保证 UE 首轮 Schema Token 严格守恒 `289`。
    """
    prims = studio_context.get("primitives") or []
    origin_cm = studio_context.get("origin_cm") or [0.0, 0.0, 0.0]
    ox = float(origin_cm[0]) if len(origin_cm) > 0 else 0.0
    oy = float(origin_cm[1]) if len(origin_cm) > 1 else 0.0
    oz = float(origin_cm[2]) if len(origin_cm) > 2 else 0.0

    compact_prims = []
    selected = studio_context.get("selected_id")
    preview = sorted(prims, key=lambda p: p.get("id") != selected) if selected else prims
    for p in preview[:60]:
        if p.get("kind") == "wall":
            compact_prims.append(
                {
                    "id": p["id"],
                    "kind": "wall",
                    "floor_id": p.get("floor_id", "F1"),
                    "x1": p["x1"],
                    "y1": p["y1"],
                    "x2": p["x2"],
                    "y2": p["y2"],
                    "height_cm": p.get("height_cm", 360),
                    "thickness_cm": p.get("thickness_cm", 30),
                    "lock": p.get("lock", "editable"),
                }
            )
        else:
            item: dict[str, Any] = {
                "id": p["id"],
                "kind": p["kind"],
                "floor_id": p.get("floor_id", "F1"),
                "x": p.get("x", 0),
                "y": p.get("y", 0),
                "lock": p.get("lock", "editable"),
            }
            for opt_k in (
                "entity_uid",
                "name",
                "note",
                "tag",
                "shape_mode",
                "width_cm",
                "depth_cm",
                "height_cm",
                "thickness_cm",
                "radius_cm",
                "angle_deg",
                "yaw_deg",
                "z_cm",
                "intensity_cd",
                "color_hex",
                "style",
                "steps",
                "sill_cm",
                "sill_height_cm",
                "link_vertical",
                "no_merge",
            ):
                if p.get(opt_k) is not None and p.get(opt_k) != "":
                    item[opt_k] = p[opt_k]
            if isinstance(p.get("points"), Sequence) and not isinstance(p.get("points"), (str, bytes)):
                pts_raw = list(p["points"])
                if len(pts_raw) <= 16:
                    item["points"] = pts_raw
                else:
                    step = max(1, len(pts_raw) // 16)
                    item["points"] = pts_raw[::step][:16]
            compact_prims.append(item)

    sem_entities = cluster_semantic_entities(studio_context)
    compact_entities = []
    ordered_entities = sorted(sem_entities, key=lambda e: selected not in e["member_ids"]) if selected else sem_entities
    for e in ordered_entities[:24]:
        fl_elev = float(e.get("floor_elevation_cm", 0.0))
        # cluster_semantic_entities 返回的是 base_z_cm 与 height_cm，精确换算 UE5 垂直 Z 区间
        base_z = float(e.get("base_z_cm", 0.0))
        ent_h = max(10.0, float(e.get("height_cm", 120.0)))
        min_z_ue = round(oz + fl_elev + base_z, 1)
        max_z_ue = round(oz + fl_elev + base_z + ent_h, 1)
        # 俯视画板 XY -> UE5 世界 XY：ue_x = ox + canvas_y, ue_y = oy + canvas_x
        min_x_ue = round(ox + float(e.get("min_y", 0.0)), 1)
        max_x_ue = round(ox + float(e.get("max_y", 0.0)), 1)
        min_y_ue = round(oy + float(e.get("min_x", 0.0)), 1)
        max_y_ue = round(oy + float(e.get("max_x", 0.0)), 1)
        compact_entities.append(
            {
                "entity_id": e["entity_id"],
                "entity_uid": e["entity_uid"],
                "ue_uid_tag": e["ue_uid_tag"],
                "semantic_name": e.get("semantic_name", ""),
                "floor_id": e["floor_id"],
                "ue_group_tag": e.get("ue_group_tag", ""),
                "member_count": e["member_count"],
                "notes": e.get("notes") or [],
                "bbox_ue_cm": {
                    "min": [min_x_ue, min_y_ue, min_z_ue],
                    "max": [max_x_ue, max_y_ue, max_z_ue],
                    "center": [
                        round((min_x_ue + max_x_ue) * 0.5, 1),
                        round((min_y_ue + max_y_ue) * 0.5, 1),
                        round((min_z_ue + max_z_ue) * 0.5, 1),
                    ],
                },
                "link_vertical": e["link_vertical"],
                "vertical_links": e["vertical_links"],
                "morphology": e["morphology_summary"],
            }
        )

    strokes = studio_context.get("strokes") or []
    zones = studio_context.get("zones") or []
    labels = studio_context.get("labels") or []
    intent_text = str(studio_context.get("intent") or "").strip()

    ctx_json = json.dumps(
        {
            "mode": studio_context.get("mode", "topdown_xy"),
            "intent": intent_text,
            "origin_cm": [ox, oy, oz],
            "active_floor_id": studio_context.get("active_floor_id", "F1"),
            "floor_height_cm": studio_context.get("floor_height_cm", 360),
            "floors": studio_context.get("floors") or [],
            "grid_cm": studio_context.get("grid_cm", 100),
            "world_width_cm": studio_context.get("world_width_cm", 2400),
            "world_depth_cm": studio_context.get("world_depth_cm", 1800),
            "selected_id": studio_context.get("selected_id") or None,
            "primitive_count": len(prims),
            "truncated_primitive_count": max(0, len(prims) - len(compact_prims)),
            "primitives_preview": compact_prims,
            "semantic_entities": compact_entities,
            "strokes_semantic": strokes[:24],
            "zones": zones[:24],
            "labels": labels[:24],
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )

    sem_prompt_section = build_semantic_entities_prompt_section(sem_entities)
    extra_semantic_lines: list[str] = []
    if intent_text:
        extra_semantic_lines.append(f"- 全局创作意图：{intent_text}")
    for st in strokes[:16]:
        st_lbl = str(st.get("label") or "").strip()
        if st_lbl:
            bb = st.get("bbox_cm") or [0, 0, 0, 0]
            ue_bb_txt = ""
            if isinstance(bb, Sequence) and len(bb) >= 4:
                ue_bb_txt = (
                    f"，UE世界XY [{round(ox + float(bb[1]), 1)}..{round(ox + float(bb[3]), 1)}, "
                    f"{round(oy + float(bb[0]), 1)}..{round(oy + float(bb[2]), 1)}]"
                )
            h_txt = f"，高度 {st.get('height_cm')}cm" if st.get("height_cm") else ""
            extra_semantic_lines.append(
                f"- 自由画笔语义（角色 `{st.get('role', 'silhouette')}`，楼层 `{st.get('floor_id', 'F1')}`"
                f"{h_txt}{ue_bb_txt}）：**{st_lbl}**"
            )
    for z in zones[:16]:
        zx = float(z.get("x", 0.0))
        zy = float(z.get("y", 0.0))
        zw = float(z.get("w", 0.0))
        zh = float(z.get("h", 0.0))
        extra_semantic_lines.append(
            f"- 语义分区（楼层 `{z.get('floor_id', 'F1')}`，画板 `({zx}, {zy})` 尺寸 `{zw}×{zh} cm`，"
            f"UE中心 `({round(ox + zy + zh * 0.5, 1)}, {round(oy + zx + zw * 0.5, 1)})`）：**{z.get('label', '分区')}**"
        )
    for lb in labels[:16]:
        if lb.get("text"):
            lx = float(lb.get("x", 0.0))
            ly = float(lb.get("y", 0.0))
            extra_semantic_lines.append(
                f"- 场景标注（UE位置 `({round(ox + ly, 1)}, {round(oy + lx, 1)})`）：**{lb.get('text')}**"
            )

    semantic_brief = ""
    if sem_prompt_section or extra_semantic_lines:
        semantic_brief = "\n\n" + "\n".join(
            part for part in (sem_prompt_section, "\n".join(extra_semantic_lines)) if part
        )

    ue_refinement_rules = (
        "\n\n[UE5 语义精细化建模铁律（Creative Massing Envelope）]\n"
        "1. 严禁忽略上述 `semantic_entities`、`strokes_semantic`、`zones`、`labels` 与 `intent`！\n"
        "2. 当用户要求在 UE5 中生成、还原或细化画板场景/语义物体时，**绝对禁止只摆单一粗糙方块/圆柱白模敷衍了事**：\n"
        "   - 每个语义实体（例如重型炮台、武器架、弹药补给箱、能量护盾、弧形霓虹顶棚、自动防卫炮塔等）给出的 `bbox_ue_cm` 只是你在 UE5 中的 3D 空间包络；\n"
        "   - 你必须调用 `execute_python` 在对应 `bbox_ue_cm` 范围内用 **多部件复合建模**（基座 + 主结构 + 装甲/框架 + 特征功能件 + 发光装饰，单个核心语义主体至少 6 到 20+ 个子部件）将其雕琢为一眼可辨的专业 3D 造型，并严格落实每个 `notes` 与 `strokes_semantic` 中的设计要求（如「弧形霓虹顶棚」需建弧形桁架 + 悬吊自发光灯带）。\n"
        "3. 坐标系与 UE 5.8 Python 避坑：\n"
        "   - 俯视画板 `(canvas_x, canvas_y)` 映射到 UE5 世界坐标为 `ue_x = ox + canvas_y`, `ue_y = oy + canvas_x`, `ue_z = oz + floor_elevation + z_cm`（可直接直接使用 `bbox_ue_cm` 中算好的世界坐标）；\n"
        "   - 严禁使用 `EditorLevelLibrary`（改用 `unreal.get_editor_subsystem(unreal.EditorActorSubsystem)` 与 `UnrealEditorSubsystem`）；\n"
        "   - 构造旋转必须用关键字参数 `unreal.Rotator(roll=..., pitch=..., yaw=...)`（UE 5.8 位置参数顺序是 roll/pitch/yaw）；\n"
        "   - 配色与发光请优先基于 `/Engine/BasicShapes/BasicShapeMaterial` 创建瞬态 `MaterialInstanceDynamic`（设置 `Color` 向量参数），避免编译新建磁盘材质触发耗时卡顿。"
    )

    collab_ops_rules = ""
    if studio_context.get("allow_edit", True):
        collab_ops_rules = (
            "\n\n[2D Studio Canvas Live Edit Protocol]\n"
            "When the user asks to add, move, resize, rename, lock, zone, label, or clear elements on the 2D Studio canvas, "
            "include ONE fenced JSON array block labelled ```studio_ops ... ``` at the end of your reply. "
            "IMPORTANT: If you ALREADY invoked `execute_python` to build or refine detailed 3D actors directly in UE5 during this turn, "
            "do NOT emit redundant ```studio_ops``` unless the user explicitly asked to also modify the 2D blueprint (avoid triggering a whitebox rebuild overwrite).\n"
            "Supported op objects:\n"
            '- {"op":"add_primitive","primitive":{"kind":"wall","x1":-600,"y1":400,"x2":600,"y2":400,"thickness_cm":30,"height_cm":360}}\n'
            '- {"op":"add_primitive","primitive":{"kind":"pillar|cover|door|window|stair|opening|light|spawn|target|custom","x":0,"y":0,"width_cm":180,"depth_cm":60,"height_cm":120,"radius_cm":40,"name":"语义名","note":"结构细化要求"}}\n'
            '- {"op":"move_primitive","id":"...","target":"selected","kind":"cover","dx":200,"dy":0}\n'
            '- {"op":"update_primitive","id":"...","target":"selected","fields":{"width_cm":240,"height_cm":150,"scale_factor":1.2,"intensity_cd":800,"name":"新名称","note":"更新备注"}}\n'
            '- custom/cover 精雕可在 fields.kit_blueprint 提交 {"version":1,"entity_uid":"目标实体 UUID","parts":[{"part_id":"base","shape":"box","size":[20,20,10],"location":[0,0,5]}]}。单位 cm，原点为包络底面中心，子件相对父件中心，禁止代码、路径和标签。\n'
            '- {"op":"delete_primitive","id":"...","target":"selected","kind":"pillar"}\n'
            '- {"op":"set_lock","id":"...","target":"selected","kind":"wall","lock":"locked|protected|editable"}\n'
            '- {"op":"add_zone","zone":{"x":-400,"y":-300,"w":800,"h":600,"label":"核心交火区","color_hex":"#38bdf8"}}\n'
            '- {"op":"add_label","label":{"x":0,"y":0,"text":"标注文字"}}\n'
            '- {"op":"clear_primitives","preserve_locked":true}\n'
            "Never mutate primitives with lock='locked'. Keep coordinates finite and snapped to grid_cm."
        )
        mode_header = "\n\n[Studio Live Collaboration Mode]\n"
    else:
        collab_ops_rules = "\n\n[Studio Read-Only Notice]\n2D canvas direct editing is disabled in this turn. Do NOT output any 2D canvas ops patch block; answer or build directly in UE5 using tools."
        mode_header = "\n\n[Studio Read-Only Context Mode]\n"

    if studio_context.get("proposal_mode"):
        mode_header = "\n\n[AI 提案预览模式]\n"
        ue_refinement_rules = "\n禁止调用 execute_python 或写入 UE5。仅通过 ```studio_ops``` JSON 数组提交画板提案，等待用户接受。"
        if not studio_context.get("allow_edit", True):
            ue_refinement_rules = "\n禁止调用 execute_python 或写入 UE5。画板只读，仅回答问题。"
            collab_ops_rules = ""
    return (
        mode_header
        + f"Current 2.5D Studio Canvas Snapshot (cm, centered around 0,0): {ctx_json}"
        + semantic_brief
        + ue_refinement_rules
        + collab_ops_rules
    )


def extract_studio_ops_from_reply(
    reply_text: str,
    studio_context: Mapping[str, Any],
) -> tuple[str, dict[str, Any] | None]:
    """从真实 LLM 文本回复中提取最后一个合法的 ```studio_ops``` 代码块并执行安全过滤。"""
    if not isinstance(reply_text, str) or "studio_ops" not in reply_text.lower():
        return reply_text, None

    matches = list(_STUDIO_OPS_BLOCK_RE.finditer(reply_text))
    if not matches:
        return reply_text, None

    raw_ops: list[Mapping[str, Any]] | None = None
    chosen_match: re.Match[str] | None = None
    for m in reversed(matches):
        candidate = m.group(1).strip()
        try:
            parsed = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, list):
            raw_ops = [item for item in parsed if isinstance(item, Mapping)]
            chosen_match = m
            break
        if isinstance(parsed, dict) and isinstance(parsed.get("ops"), list):
            raw_ops = [item for item in parsed["ops"] if isinstance(item, Mapping)]
            chosen_match = m
            break

    if raw_ops is None or chosen_match is None:
        return reply_text, None

    patch = validate_and_filter_studio_ops(raw_ops, studio_context)
    cleaned_reply = (reply_text[: chosen_match.start()] + reply_text[chosen_match.end() :]).strip()
    if not cleaned_reply and patch.get("proposal_mode"):
        cleaned_reply = f"画板提案待确认：{patch['summary']}"
    if not cleaned_reply:
        cleaned_reply = f"已根据指令同步修改画板：{patch['summary']}（可按 Ctrl+Z 一键撤销）。"
    if patch["applied_count"] == 0 and patch["blocked_count"] == 0:
        return cleaned_reply, None
    return cleaned_reply, patch


def _extract_count(
    text: str,
    default: int = 1,
    *,
    max_val: int = 12,
    keywords: Sequence[str] | None = None,
) -> int:
    """近邻滑窗计数提取算法：从中文/阿拉伯数字中精确提取目标图元的数量。

    算法说明：
    当一句复合指令包含多个品类（如“加 4 根对称柱子和 2 个战术掩体”）时，若从整句开头
    扫描会误把前一个品类的数量套给后一个品类。因此当传入 `keywords` 时，先定位该品类
    关键词在句中的位置，仅取其前 14 个字符作为局部上下文窗口提取紧邻数量词。
    """
    window = text
    if keywords:
        hit_pos = -1
        for kw in keywords:
            idx = text.find(kw)
            if idx >= 0 and (hit_pos < 0 or idx < hit_pos):
                hit_pos = idx
        if hit_pos >= 0:
            window = text[max(0, hit_pos - 14) : hit_pos + 6]

    matches = list(re.finditer(r"(\d+)\s*(?:根|个|堵|面|扇|盏|座|排|组|处|块|条)", window))
    if matches:
        # 取局部窗口内最靠近目标关键词的最后一个量词匹配（解决“4 根柱子和 2 个掩体”）
        return max(1, min(max_val, int(matches[-1].group(1))))
    best_pos = -1
    best_num: int | None = None
    for cn, num in sorted(_CN_NUM_MAP.items(), key=lambda kv: -len(kv[0])):
        for cm in re.finditer(rf"{cn}\s*(?:根|个|堵|面|扇|盏|座|排|组|处|块|条)", window):
            if cm.start() > best_pos:
                best_pos = cm.start()
                best_num = num
    if best_num is not None:
        return max(1, min(max_val, best_num))
    return default


def _extract_distance(text: str, default: float) -> float:
    """从自然语言中提取厘米距离（如 '右移 200'、'移动 300cm'、'平移 2 米'）。"""
    m_meter = re.search(r"(-?\d+(?:\.\d+)?)\s*(?:米|m)\b", text, flags=re.IGNORECASE)
    if m_meter:
        return _finite_float(float(m_meter.group(1)) * 100.0, default, lo=10.0, hi=5000.0)
    m_cm = re.search(r"(?:移|动|偏|长|宽|高|距)\D{0,4}(\d+(?:\.\d+)?)", text)
    if m_cm:
        return _finite_float(m_cm.group(1), default, lo=10.0, hi=5000.0)
    return default


def _anchor_center_from_text(text: str, ctx: Mapping[str, Any]) -> tuple[float, float]:
    """根据中文方位词（左/右/上/下/北/南/东/西/中央/四角）计算画板锚点坐标并做网格吸附。"""
    w = float(ctx.get("world_width_cm") or 2400.0)
    d = float(ctx.get("world_depth_cm") or 1800.0)
    grid = float(ctx.get("grid_cm") or 100.0)
    cx, cy = 0.0, 0.0
    if any(k in text for k in ("左侧", "左边", "西侧", "西边", "靠左")):
        cx = -w * 0.22
    elif any(k in text for k in ("右侧", "右边", "东侧", "东边", "靠右")):
        cx = w * 0.22
    if any(k in text for k in ("上方", "上边", "北侧", "北边", "顶部", "靠上")):
        cy = d * 0.22
    elif any(k in text for k in ("下方", "下边", "南侧", "南边", "底部", "入口", "靠下")):
        cy = -d * 0.22
    return _snap_to_grid(cx, grid), _snap_to_grid(cy, grid)


def _symmetric_positions(count: int, cx: float, cy: float, spacing: float, grid: float) -> list[tuple[float, float]]:
    """对称几何排布算法：
    - 1 个：置于锚点中心；
    - 2 个：沿 X 轴左右镜像对称；
    - 4 个：围绕锚点呈 2x2 矩形对称四角（建筑柱网/掩体阵常见排布）；
    - 其他数量：沿 X 轴等距居中分布（超过 6 个自动拆为 2 行网格防越界）。
    """
    if count <= 1:
        return [(_snap_to_grid(cx, grid), _snap_to_grid(cy, grid))]
    if count == 2:
        half = spacing * 0.65
        return [
            (_snap_to_grid(cx - half, grid), _snap_to_grid(cy, grid)),
            (_snap_to_grid(cx + half, grid), _snap_to_grid(cy, grid)),
        ]
    if count == 4:
        hx = spacing * 0.75
        hy = spacing * 0.55
        return [
            (_snap_to_grid(cx - hx, grid), _snap_to_grid(cy + hy, grid)),
            (_snap_to_grid(cx + hx, grid), _snap_to_grid(cy + hy, grid)),
            (_snap_to_grid(cx - hx, grid), _snap_to_grid(cy - hy, grid)),
            (_snap_to_grid(cx + hx, grid), _snap_to_grid(cy - hy, grid)),
        ]
    if count <= 6:
        start_x = cx - spacing * (count - 1) / 2.0
        return [(_snap_to_grid(start_x + i * spacing, grid), _snap_to_grid(cy, grid)) for i in range(count)]
    cols = math.ceil(count / 2)
    pts: list[tuple[float, float]] = []
    for idx in range(count):
        row = idx // cols
        col = idx % cols
        px = cx + (col - (cols - 1) / 2.0) * spacing
        py = cy + (0.5 - row) * spacing
        pts.append((_snap_to_grid(px, grid), _snap_to_grid(py, grid)))
    return pts


def _detect_target_kind(text: str) -> str | None:
    """识别用户口语中指代的图元种类。"""
    mapping: tuple[tuple[tuple[str, ...], str], ...] = (
        (("墙", "围墙", "隔墙", "wall"), "wall"),
        (("门洞", "大门", "入口门", "door"), "door"),
        (("窗洞", "窗户", "落地窗", "window"), "window"),
        (("柱子", "立柱", "石柱", "柱阵", "pillar"), "pillar"),
        (("掩体", "矮墙", "沙袋", "箱子", "货箱", "cover"), "cover"),
        (("楼梯", "台阶", "阶梯", "stair"), "stair"),
        (("开洞", "天井", "楼梯井", "opening"), "opening"),
        (("灯光", "点光源", "灯", "光源", "light"), "light"),
        (("出生点", "出生", "起点", "spawn"), "spawn"),
        (("靶标", "靶子", "目标点", "target"), "target"),
        (("自定义", "白模", "家具", "展台", "雕塑", "战术台", "喷泉", "吧台", "custom"), "custom"),
    )
    low = text.lower()
    for keys, kind in mapping:
        if any(k in low for k in keys):
            return kind
    return None


def plan_mock_studio_ops(
    user_text: str,
    studio_context: Mapping[str, Any],
) -> dict[str, Any] | None:
    """Mock 免 Key 演练模式下的即时画板协作规划器。

    设计原则：
    - 严守向后兼容：遇到旧版 6 项 Harness 安全演练提示词直接返回 None，交回原 Mock 工具链。
    - 当用户发出画板编辑意图（新增/布局围墙/移动/缩放/改名/锁定/解锁/分区/标注/删除/清空）时，
      输出经 `validate_and_filter_studio_ops` 三级锁过滤后的精确 `studio_patch` 与中文回执。
    """
    text = (user_text or "").strip()
    if not text or not studio_context.get("allow_edit", True):
        return None

    low = text.lower()
    if any(pat in low for pat in _LEGACY_HARNESS_DEMO_PATTERNS):
        return None

    grid = float(studio_context.get("grid_cm") or 100.0)
    floor_id = str(studio_context.get("active_floor_id") or "F1")
    floor_h = float(studio_context.get("floor_height_cm") or 360.0)
    selected_id = str(studio_context.get("selected_id") or "")
    raw_ops: list[dict[str, Any]] = []

    if "能源站" in text and selected_id and any(k in text for k in ("精雕", "改成", "改为")):
        entity = _kit_target(studio_context, selected_id)
        if not entity:
            return None
        raw_ops.append(dict(op="update_primitive", id=selected_id,
                            fields=dict(kit_blueprint=_power_station(entity))))

    # 1. 清空画板 / 清空当前层
    elif any(k in text for k in ("清空画板", "清空画布", "清空白模", "清空当前层", "全部清除")):
        raw_ops.append({"op": "clear_primitives", "floor_id": floor_id, "preserve_locked": True})

    # 2. 三级结构锁切换（锁定 / 保护 / 解锁）
    elif any(k in text for k in ("锁定", "上锁", "解锁", "取消锁定", "设为保护", "设为可编辑")):
        if any(k in text for k in ("解锁", "取消锁定", "设为可编辑")):
            lock_level = "editable"
        elif "保护" in text:
            lock_level = "protected"
        else:
            lock_level = "locked"
        target_kind = _detect_target_kind(text)
        if any(k in text for k in ("选中", "这个", "当前选中")) and selected_id:
            raw_ops.append({"op": "set_lock", "target": "selected", "lock": lock_level})
        elif target_kind:
            raw_ops.append({"op": "set_lock", "kind": target_kind, "lock": lock_level})
        else:
            raw_ops.append({"op": "set_lock", "target": "all", "lock": lock_level})

    # 3. 移动既有图元（选中项或某类图元）
    elif any(k in text for k in ("右移", "左移", "上移", "下移", "移动", "平移", "挪")):
        dist = _extract_distance(text, max(100.0, grid * 2.0))
        dx, dy = 0.0, 0.0
        if any(k in text for k in ("左移", "往左", "向左")):
            dx = -dist
        elif any(k in text for k in ("右移", "往右", "向右")):
            dx = dist
        if any(k in text for k in ("上移", "往上", "向上", "往北", "向北")):
            dy = dist
        elif any(k in text for k in ("下移", "往下", "向下", "往南", "向南")):
            dy = -dist
        if dx == 0.0 and dy == 0.0:
            dx = dist
        target_kind = _detect_target_kind(text)
        if any(k in text for k in ("选中", "这个", "当前")) and selected_id:
            raw_ops.append({"op": "move_primitive", "target": "selected", "dx": dx, "dy": dy})
        elif target_kind:
            raw_ops.append({"op": "move_primitive", "kind": target_kind, "dx": dx, "dy": dy})
        elif selected_id:
            raw_ops.append({"op": "move_primitive", "target": "selected", "dx": dx, "dy": dy})

    # 4. 缩放 / 改名 / 改高 / 调亮图元（支持一句同时改高度与调亮）
    elif any(k in text for k in ("放大", "缩小", "加长", "加宽", "加高", "改名为", "命名为", "重命名", "亮一点", "调亮", "太暗", "暗一点", "调暗")):
        fields: dict[str, Any] = {}
        if "放大" in text or "加长" in text or "加宽" in text:
            fields["scale_factor"] = 1.3
        elif "缩小" in text:
            fields["scale_factor"] = 0.75
        if "加高" in text:
            fields["height_cm"] = _extract_distance(text, 240.0)
        name_m = re.search(r"(?:改名为|命名为|重命名为|叫)[\s「“\"']?([^\s，。！,」”\"']{1,32})", text)
        if name_m:
            fields["name"] = name_m.group(1)
        if fields:
            target_kind = _detect_target_kind(text)
            if selected_id and (any(k in text for k in ("选中", "这个", "当前")) or not target_kind):
                raw_ops.append({"op": "update_primitive", "target": "selected", "fields": fields})
            elif target_kind:
                raw_ops.append({"op": "update_primitive", "kind": target_kind, "fields": fields})
        if any(k in text for k in ("亮一点", "调亮", "太暗", "暗一点", "调暗")):
            want_bright = any(k in text for k in ("亮一点", "调亮", "太暗"))
            has_lights = any(
                p.get("kind") == "light" and str(p.get("floor_id") or floor_id) == floor_id
                for p in (studio_context.get("primitives") or [])
            )
            if has_lights:
                raw_ops.append(
                    {
                        "op": "update_primitive",
                        "kind": "light",
                        "fields": {"intensity_cd": 1200.0 if want_bright else 180.0},
                    }
                )
            elif want_bright:
                raw_ops.append(
                    {
                        "op": "add_primitive",
                        "primitive": {
                            "kind": "light",
                            "floor_id": floor_id,
                            "x": 0.0,
                            "y": 0.0,
                            "z_cm": min(320.0, floor_h - 40.0),
                            "intensity_cd": 1200.0,
                            "color_hex": "#e0f2fe",
                        },
                    }
                )

    # 5. 删除选中或某类画板图元
    elif any(k in text for k in ("删掉", "删除", "移除", "去掉")) and any(
        k in text for k in ("选中", "画板", "图元", "墙", "门", "窗", "柱", "掩体", "灯", "靶", "楼梯", "开洞", "自定义")
    ):
        target_kind = _detect_target_kind(text)
        if any(k in text for k in ("选中", "这个", "当前")) and selected_id:
            raw_ops.append({"op": "delete_primitive", "target": "selected"})
        elif target_kind:
            raw_ops.append({"op": "delete_primitive", "kind": target_kind})

    # 6. 新增图元 / 一键房间围墙 / 复合布局 / 分区 / 标注
    else:
        has_create_verb = any(
            k in text
            for k in (
                "画",
                "加",
                "放",
                "摆",
                "建",
                "添",
                "生成",
                "布置",
                "创建",
                "做一",
                "做个",
                "来一",
                "来个",
                "搞个",
                "整一",
                "整个",
                "搭个",
                "造一",
                "造个",
                "设计一",
                "设计个",
            )
        )
        has_canvas_noun = (
            _detect_target_kind(text) is not None
            or any(k in text for k in ("围墙", "外墙", "房间", "大厅", "竞技场", "靶场", "分区", "区域", "标注", "注释"))
        )
        if not (has_create_verb and has_canvas_noun):
            return None

        cx, cy = _anchor_center_from_text(text, studio_context)

        # 6a. 围合房间 / 一圈外墙 / 竞技场骨架
        if any(k in text for k in ("一圈外墙", "四面墙", "围墙", "房间", "大厅", "竞技场", "靶场")):
            hw = _snap_to_grid(min(700.0, float(studio_context.get("world_width_cm") or 2400.0) * 0.30), grid)
            hd = _snap_to_grid(min(500.0, float(studio_context.get("world_depth_cm") or 1800.0) * 0.28), grid)
            for tag, x1, y1, x2, y2 in (
                ("north_wall", -hw, hd, hw, hd),
                ("south_wall", -hw, -hd, hw, -hd),
                ("west_wall", -hw, -hd, -hw, hd),
                ("east_wall", hw, -hd, hw, hd),
            ):
                raw_ops.append(
                    {
                        "op": "add_primitive",
                        "primitive": {
                            "kind": "wall",
                            "floor_id": floor_id,
                            "x1": x1,
                            "y1": y1,
                            "x2": x2,
                            "y2": y2,
                            "thickness_cm": 30,
                            "height_cm": floor_h,
                            "tag": tag,
                        },
                    }
                )
            if any(k in text for k in ("门", "入口", "房间", "大厅", "竞技场", "靶场")):
                raw_ops.append(
                    {
                        "op": "add_primitive",
                        "primitive": {
                            "kind": "door",
                            "floor_id": floor_id,
                            "x": 0,
                            "y": -hd,
                            "width_cm": 240,
                            "height_cm": 260,
                            "angle_deg": 0,
                            "tag": "main_gate",
                        },
                    }
                )
        elif "墙" in text:
            half_len = _snap_to_grid(350.0, grid)
            is_vertical = any(k in text for k in ("竖", "左", "右", "东", "西"))
            if is_vertical:
                x1, y1, x2, y2 = cx, cy - half_len, cx, cy + half_len
            else:
                x1, y1, x2, y2 = cx - half_len, cy, cx + half_len, cy
            raw_ops.append(
                {
                    "op": "add_primitive",
                    "primitive": {
                        "kind": "wall",
                        "floor_id": floor_id,
                        "x1": x1,
                        "y1": y1,
                        "x2": x2,
                        "y2": y2,
                        "thickness_cm": 30,
                        "height_cm": floor_h,
                        "tag": "ai_wall",
                    },
                }
            )
            if "门" in text:
                raw_ops.append(
                    {
                        "op": "add_primitive",
                        "primitive": {
                            "kind": "door",
                            "floor_id": floor_id,
                            "x": cx,
                            "y": cy,
                            "width_cm": 220,
                            "height_cm": 260,
                            "angle_deg": 90 if is_vertical else 0,
                            "tag": "ai_door",
                        },
                    }
                )

        # 6b. 单独的门洞 / 窗洞
        if "门洞" in text and not any(
            op.get("primitive", {}).get("kind") == "door" for op in raw_ops
        ):
            raw_ops.append(
                {
                    "op": "add_primitive",
                    "primitive": {
                        "kind": "door",
                        "floor_id": floor_id,
                        "x": cx,
                        "y": cy,
                        "width_cm": 220,
                        "height_cm": 260,
                        "angle_deg": 0,
                    },
                }
            )
        if any(k in text for k in ("窗洞", "窗户", "落地窗")):
            raw_ops.append(
                {
                    "op": "add_primitive",
                    "primitive": {
                        "kind": "window",
                        "floor_id": floor_id,
                        "x": cx,
                        "y": cy,
                        "width_cm": 220,
                        "height_cm": 140,
                        "sill_cm": 100,
                        "angle_deg": 0,
                    },
                }
            )

        # 6c. 柱子阵列（支持自动对称四角 / 水平均分）
        if any(k in text for k in ("柱子", "立柱", "石柱", "柱阵")):
            cnt = _extract_count(
                text,
                default=4 if "柱阵" in text or "对称" in text else 2,
                keywords=("柱子", "立柱", "石柱", "柱阵"),
            )
            for idx, (px, py) in enumerate(_symmetric_positions(cnt, cx, cy, max(300.0, grid * 3.0), grid), 1):
                raw_ops.append(
                    {
                        "op": "add_primitive",
                        "primitive": {
                            "kind": "pillar",
                            "floor_id": floor_id,
                            "x": px,
                            "y": py,
                            "radius_cm": 40,
                            "height_cm": floor_h,
                            "shape": "cube" if "方柱" in text else "cylinder",
                            "tag": f"ai_pillar_{idx}",
                        },
                    }
                )

        # 6d. 掩体 / 沙袋 / 矮墙
        if any(k in text for k in ("掩体", "矮墙", "沙袋", "货箱")):
            cnt = _extract_count(text, default=2, keywords=("掩体", "矮墙", "沙袋", "货箱"))
            cover_name = "沙袋掩体" if "沙袋" in text else ("货箱掩体" if "货箱" in text else "战术掩体")
            for idx, (px, py) in enumerate(_symmetric_positions(cnt, cx, cy - 100.0, max(280.0, grid * 3.0), grid), 1):
                raw_ops.append(
                    {
                        "op": "add_primitive",
                        "primitive": {
                            "kind": "cover",
                            "floor_id": floor_id,
                            "x": px,
                            "y": py,
                            "width_cm": 180,
                            "depth_cm": 60,
                            "height_cm": 115,
                            "angle_deg": 0,
                            "name": cover_name,
                            "color_hex": "#10b981",
                            "tag": f"ai_cover_{idx}",
                        },
                    }
                )

        # 6e. 楼梯 / 开洞 / 灯光 / 出生点 / 靶标 / 自定义语义白模
        if any(k in text for k in ("楼梯", "台阶", "阶梯")):
            raw_ops.append(
                {
                    "op": "add_primitive",
                    "primitive": {
                        "kind": "stair",
                        "floor_id": floor_id,
                        "x": cx + 200.0,
                        "y": cy,
                        "width_cm": 160,
                        "depth_cm": 360,
                        "height_cm": floor_h,
                        "style": "spiral" if "旋转" in text else "straight",
                        "steps": 14,
                    },
                }
            )
        if any(k in text for k in ("开洞", "天井", "楼梯井")):
            raw_ops.append(
                {
                    "op": "add_primitive",
                    "primitive": {
                        "kind": "opening",
                        "floor_id": floor_id,
                        "x": cx,
                        "y": cy,
                        "width_cm": 320,
                        "depth_cm": 320,
                    },
                }
            )
        if any(k in text for k in ("灯光", "点光源", "灯", "光源")):
            cnt = _extract_count(text, default=1, max_val=6, keywords=("点光源", "灯光", "光源", "灯"))
            color_hex = "#fbbf24" if any(k in text for k in ("暖", "黄", "金")) else "#38bdf8"
            for idx, (px, py) in enumerate(_symmetric_positions(cnt, cx, cy, max(360.0, grid * 4.0), grid), 1):
                raw_ops.append(
                    {
                        "op": "add_primitive",
                        "primitive": {
                            "kind": "light",
                            "floor_id": floor_id,
                            "x": px,
                            "y": py,
                            "z_cm": min(310.0, floor_h - 40.0),
                            "intensity_cd": 320,
                            "color_hex": color_hex,
                            "tag": f"ai_light_{idx}",
                        },
                    }
                )
        if any(k in text for k in ("出生点", "出生", "起点")):
            raw_ops.append(
                {
                    "op": "add_primitive",
                    "primitive": {
                        "kind": "spawn",
                        "floor_id": floor_id,
                        "x": cx,
                        "y": _snap_to_grid(cy - 300.0, grid),
                        "z_cm": 100,
                        "yaw_deg": 0,
                    },
                }
            )
        if any(k in text for k in ("靶标", "靶子", "目标点")):
            cnt = _extract_count(text, default=1, max_val=6, keywords=("靶标", "靶子", "目标点"))
            for idx, (px, py) in enumerate(_symmetric_positions(cnt, cx, cy + 300.0, max(240.0, grid * 2.5), grid), 1):
                raw_ops.append(
                    {
                        "op": "add_primitive",
                        "primitive": {
                            "kind": "target",
                            "floor_id": floor_id,
                            "x": px,
                            "y": py,
                            "z_cm": 150,
                            "radius_cm": 45,
                            "tag": f"ai_target_{idx}",
                        },
                    }
                )
        for custom_kw, default_color in (
            ("战术台", "#c084fc"),
            ("全息台", "#22d3ee"),
            ("吧台", "#f59e0b"),
            ("喷泉", "#38bdf8"),
            ("雕塑", "#a855f7"),
            ("展台", "#f59e0b"),
            ("自定义", "#f59e0b"),
        ):
            if custom_kw in text:
                raw_ops.append(
                    {
                        "op": "add_primitive",
                        "primitive": {
                            "kind": "custom",
                            "floor_id": floor_id,
                            "name": custom_kw if custom_kw != "自定义" else "自定义语义块",
                            "note": _clean_text(text, 120),
                            "x": cx,
                            "y": cy,
                            "width_cm": 220,
                            "depth_cm": 140,
                            "height_cm": 115,
                            "color_hex": default_color,
                        },
                    }
                )
                break

        # 6f. 语义分区 / 场景标注
        if any(k in text for k in ("分区", "区域")):
            z_name_m = re.search(r"[「“\"]([^」”\"]{1,24})[」”\"]", text)
            z_label = z_name_m.group(1) if z_name_m else "AI 语义分区"
            raw_ops.append(
                {
                    "op": "add_zone",
                    "zone": {
                        "floor_id": floor_id,
                        "x": cx - 300.0,
                        "y": cy - 250.0,
                        "w": 600.0,
                        "h": 500.0,
                        "color_hex": "#38bdf8",
                        "label": z_label,
                    },
                }
            )
        if any(k in text for k in ("标注", "标签", "注释")):
            lb_m = re.search(r"[「“\"]([^」”\"]{1,40})[」”\"]", text)
            lb_text = lb_m.group(1) if lb_m else _clean_text(text, 40)
            raw_ops.append(
                {
                    "op": "add_label",
                    "label": {"floor_id": floor_id, "x": cx, "y": cy, "text": lb_text},
                }
            )

    if not raw_ops:
        return None

    patch = validate_and_filter_studio_ops(raw_ops, studio_context)
    if patch["applied_count"] == 0 and patch["blocked_count"] == 0:
        return None

    if patch.get("proposal_mode"):
        return {"reply": f"画板提案待确认：{patch['summary']}", "studio_patch": patch}
    reply_lines = [
        f"已完成**画板即时协作修改**（Mock 免 Key 演练模式，楼层 `{floor_id}`）：",
        f"- 执行摘要：{patch['summary']}",
    ]
    if patch["blocked_ops"]:
        blocked_ids = "、".join(str(b.get("id") or "") for b in patch["blocked_ops"][:6])
        reply_lines.append(f"- 结构锁护栏拦截：{blocked_ids} 已设为 `locked`，本次未做改动。")
    reply_lines.append("- 提示：画板已同步重绘并压入单步历史，按 `Ctrl+Z` 或点击下方「撤销本次画板改动」即可一键回退。")
    return {
        "reply": "\n".join(reply_lines),
        "studio_patch": patch,
    }
