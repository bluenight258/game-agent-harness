"""UE 5.8 AssetRegistry 资产索引、中英语义+尺寸双维度检索与偏心枢轴自动贴地替换引擎。

核心定位：打通「白模占位 → 真实美术资产库（Fab / Megascans / 团队 Content）智能检索替换 →
无匹配无缝降级程序化自由雕塑」的商业级 UE 生产闭环。

设计要点：
1. 一次扫描、本地缓存：通过 `AssetRegistryHelpers.get_asset_registry()` 批量读取真实 `StaticMesh`
   的本地包围盒（`get_bounding_box()`）、尺寸与偏心枢轴信息，输出本地 `asset_catalog.json`；
2. 双维度混合检索：中英美术词典语义扩展 + 驼峰/下划线智能分词 + 包围盒体积/长宽比相似度重排
   （自动惩罚超比例巨型/微缩干扰资产，且零语义命中严格返回 0.0 杜绝乱替换）；
3. 零悬空零拉扁替换：自动对比 0° / 90° 最佳贴合朝向、安全钳位形变比（默认 <= 1.45）、精确补偿
   3D 偏心 Pivot 与底面偏移，确保无论美术资产原点在中心/底面/角落均 0.0 cm 严丝合缝贴地；
4. 隐藏蓝图代理架构：被替换的 `protected` 白模切换为无碰撞隐藏代理（`UEH_SculptedAnchor`），
   100% 支持幂等重跑、随时切换资产、撤销还原与 `verify-lock` 0% 锁定结构篡改校验；
5. 全程零废弃 API、零 `.uasset`/`.umap` 写盘、全关键字 `unreal.Rotator(pitch=..., yaw=..., roll=...)`，
   全部写入包裹在 `ScopedEditorTransaction` 内并通过 L1 `SchemaValidator` AST 检验。
"""

from __future__ import annotations

import base64
from datetime import datetime, timezone
import json
import math
import re
from typing import Any, Mapping, Sequence

# 中英双语关卡美术同义词簇（每组内任意命中均触发跨语言语义关联）
BILINGUAL_SYNONYM_GROUPS: tuple[tuple[str, ...], ...] = (
    ("沙袋", "麻袋", "防护袋", "sandbag", "sandbags", "sack", "sacks", "berm"),
    ("掩体", "碉堡", "护堡", "防爆墙", "护墙", "路障", "cover", "bunker", "barrier", "barricade", "jersey", "blockade", "concrete"),
    ("全息", "全息台", "战术台", "指挥台", "沙盘", "holo", "hologram", "holotable", "holodesk", "tactical", "command", "warroom"),
    ("桌面", "桌子", "操作台", "台子", "控制台", "table", "desk", "console", "workbench", "counter"),
    ("补给终端", "终端", "终端机", "自助机", "信息亭", "机柜", "terminal", "kiosk", "vending", "dispenser", "server", "rack", "panel"),
    ("补给", "补给箱", "弹药箱", "军需箱", "木箱", "货箱", "箱子", "supply", "ammo", "crate", "crates", "box", "cargo", "chest", "case"),
    ("通信塔", "信号塔", "铁塔", "雷达塔", "天线", "雷达", "tower", "radar", "antenna", "comms", "comm", "mast", "relay", "dish", "satellite"),
    ("油桶", "铁桶", "燃料桶", "barrel", "drum", "fuel", "canister", "tank"),
    ("集装箱", "货柜", "container", "shipping", "freight"),
    ("柱子", "立柱", "承重柱", "pillar", "column", "post", "stanchion"),
    ("护栏", "栏杆", "围栏", "铁丝网", "railing", "rail", "fence", "guardrail", "handrail"),
    ("楼梯", "台阶", "扶梯", "stair", "stairs", "staircase", "step", "steps", "ramp"),
    ("大门", "门框", "门", "door", "doorframe", "gate", "archway", "portal", "entry"),
    ("窗户", "窗框", "射击窗", "window", "windowframe", "shutter", "grille"),
    ("墙体", "墙壁", "护墙板", "wall", "panel", "partition", "bulkhead"),
    ("地板", "楼板", "地砖", "平台", "floor", "slab", "deck", "tile", "grate"),
    ("路灯", "灯具", "探照灯", "照明灯", "lamp", "light", "lantern", "floodlight", "streetlight", "sconce"),
    ("管道", "水管", "通风管", "pipe", "duct", "vent", "conduit", "cable"),
    ("监控", "摄像头", "炮塔", "机枪塔", "camera", "cctv", "turret", "sentry"),
    ("车辆", "卡车", "吉普", "装甲车", "vehicle", "truck", "car", "apc", "jeep", "humvee"),
    ("货架", "储物架", "架子", "shelf", "shelving", "rack", "storage"),
    ("椅子", "座椅", "长凳", "chair", "seat", "bench", "stool"),
    ("树木", "树", "灌木", "植被", "tree", "bush", "foliage", "plant", "pine"),
    ("岩石", "石头", "巨石", "rock", "stone", "boulder", "cliff"),
    ("警示", "路锥", "标牌", "霓虹", "sign", "cone", "beacon", "neon", "hazard"),
)

# 剥离方位、楼层、前缀、通用编号等非资产语义噪音词（避免「屋顶通信塔底座」误匹配到「屋顶」或「底座」）
_QUERY_NOISE_PATTERNS: tuple[str, ...] = (
    r"^exp[a-z0-9]+_[a-z0-9]+_",
    r"^native_",
    r"^custom_f\d+_",
    r"^custom_",
    r"^studio_",
    r"^ueh_",
    r"^cov_",
    r"^prop_",
    r"^sm_",
    r"^bp_",
    r"^mi_",
    r"^m_",
    r"_seg\d+$",
    r"_cseg\d+$",
    r"_cjoint\d+$",
    r"_pbox\d+$",
)

_STOP_TOKENS = frozenset(
    {
        "sm",
        "bp",
        "mi",
        "m",
        "t",
        "sk",
        "ueh",
        "native",
        "custom",
        "studio",
        "prop",
        "asset",
        "mesh",
        "static",
        "actor",
        "demo",
        "game",
        "content",
        "assets",
        "meshes",
        "props",
        "left",
        "right",
        "mid",
        "front",
        "back",
        "north",
        "south",
        "east",
        "west",
        "top",
        "bottom",
        "base",
        "f1",
        "f2",
        "f3",
        "1f",
        "2f",
        "3f",
        "a",
        "b",
        "c",
        "d",
        "01",
        "02",
        "03",
        "04",
        "05",
        "1",
        "2",
        "3",
        "西侧",
        "东侧",
        "北侧",
        "南侧",
        "中东",
        "东南",
        "西南",
        "东北",
        "西北",
        "屋顶",
        "底座",
        "弧形",
        "u型",
        "一楼",
        "二楼",
    }
)

_CN_SYNONYM_WORDS: tuple[str, ...] = tuple(
    sorted(
        {w for grp in BILINGUAL_SYNONYM_GROUPS for w in grp if any("\u4e00" <= ch <= "\u9fff" for ch in w)},
        key=len,
        reverse=True,
    )
)


def _r(val: float, ndigits: int = 2) -> float:
    return round(float(val), ndigits)


def _tokenize_identifier(text: str) -> list[str]:
    """智能切分中英文混合标识符（支持 CamelCase、下划线、路径斜杠与中文美术词根）。"""
    raw = str(text or "").strip()
    if not raw:
        return []
    # 先剥离常见测试/命名空间前缀
    cleaned = raw
    for pat in _QUERY_NOISE_PATTERNS:
        cleaned = re.sub(pat, "", cleaned, flags=re.IGNORECASE)

    # CamelCase 拆分（如 HoloConsole -> Holo Console, SciFi -> Sci Fi）
    split_camel = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", cleaned)
    split_camel = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", split_camel)

    tokens: list[str] = []
    # 1. 提取英文与数字词元
    for tok in re.findall(r"[A-Za-z][A-Za-z0-9]*", split_camel):
        low = tok.lower()
        if len(low) >= 2 and low not in _STOP_TOKENS:
            tokens.append(low)
            # 简单复数归一化（sandbags -> sandbag）
            if low.endswith("s") and len(low) >= 4 and not low.endswith("ss"):
                tokens.append(low[:-1])

    # 2. 提取中文词典词根（最长优先，同时保留整段中文片段）
    for cn_seg in re.findall(r"[\u4e00-\u9fff]+", cleaned):
        if cn_seg in _STOP_TOKENS:
            continue
        matched_any = False
        rem = cn_seg
        for w in _CN_SYNONYM_WORDS:
            if w in rem and w not in _STOP_TOKENS:
                tokens.append(w)
                rem = rem.replace(w, " ")
                matched_any = True
        if not matched_any and len(cn_seg) >= 2:
            tokens.append(cn_seg)

    # 去重保序
    seen: set[str] = set()
    out: list[str] = []
    for t in tokens:
        if t not in seen:
            seen.add(t)
            out.append(t)
    return out


def expand_bilingual_query_concepts(query: str) -> list[set[str]]:
    """将查询文本解析为一组「跨语言概念同义词集合」（用于计算概念覆盖率与精确匹配）。"""
    base_tokens = _tokenize_identifier(query)
    concepts: list[set[str]] = []
    used_groups: set[int] = set()

    for tok in base_tokens:
        matched_grp = False
        for g_idx, grp in enumerate(BILINGUAL_SYNONYM_GROUPS):
            if tok in grp:
                matched_grp = True
                if g_idx not in used_groups:
                    used_groups.add(g_idx)
                    concepts.append(set(grp))
        if not matched_grp:
            concepts.append({tok})

    return concepts


def _compute_size_similarity(
    asset_size_cm: Sequence[float] | None,
    target_size_cm: Sequence[float] | None,
) -> float:
    """计算资产原生尺寸与目标白模包络的体积尺度 + 形态长宽比相似度（[0, 1]）。"""
    if not asset_size_cm or not target_size_cm or len(asset_size_cm) < 3 or len(target_size_cm) < 3:
        return 0.5
    aw, ad, ah = [max(1.0, abs(float(v))) for v in asset_size_cm[:3]]
    tw, td, th = [max(1.0, abs(float(v))) for v in target_size_cm[:3]]

    a_vol = aw * ad * ah
    t_vol = tw * td * th
    scale_ratio = (a_vol / t_vol) ** (1.0 / 3.0)
    vol_sim = math.exp(-0.85 * abs(math.log(max(1e-4, scale_ratio))))

    # 水平两轴排序后比长宽比（天然容忍资产长轴在 X 还是 Y 差 90°）
    a_xy = sorted([aw, ad])
    t_xy = sorted([tw, td])
    r_xy_a = a_xy[1] / max(1.0, a_xy[0])
    r_xy_t = t_xy[1] / max(1.0, t_xy[0])
    r_h_a = ah / max(1.0, a_xy[1])
    r_h_t = th / max(1.0, t_xy[1])
    aspect_err = abs(math.log(max(1e-3, r_xy_a / r_xy_t))) + abs(math.log(max(1e-3, r_h_a / r_h_t)))
    aspect_sim = math.exp(-0.65 * aspect_err)

    sim = 0.58 * vol_sim + 0.42 * aspect_sim

    # 极端尺度差硬惩罚（防止 20m 巨型集装箱或 5cm 螺丝钉混入 1m 道具候选）
    max_edge_ratio = max(aw, ad, ah) / max(tw, td, th)
    if max_edge_ratio > 5.0 or max_edge_ratio < 0.2:
        sim *= 0.20
    elif max_edge_ratio > 3.0 or max_edge_ratio < 0.33:
        sim *= 0.55

    return round(max(0.0, min(1.0, sim)), 4)


def compute_fit_transform(
    asset_rec: Mapping[str, Any],
    *,
    target_bounds_origin_cm: Sequence[float],
    target_size_cm: Sequence[float],
    target_yaw_deg: float = 0.0,
    max_aspect_distortion: float = 1.45,
) -> dict[str, Any]:
    """根据资产真实本地包围盒与偏心 Pivot，计算零悬空贴地、自动 0°/90° 朝向择优与防拉扁缩放的放置变换。"""
    bmin = [float(v) for v in (asset_rec.get("bounds_min_cm") or [-50.0, -50.0, -50.0])]
    bmax = [float(v) for v in (asset_rec.get("bounds_max_cm") or [50.0, 50.0, 50.0])]
    aw = max(1.0, bmax[0] - bmin[0])
    ad = max(1.0, bmax[1] - bmin[1])
    ah = max(1.0, bmax[2] - bmin[2])

    tx, ty, tz = [float(v) for v in target_bounds_origin_cm[:3]]
    tw, td, th = [max(5.0, abs(float(v))) for v in target_size_cm[:3]]
    max_dist = max(1.05, float(max_aspect_distortion))

    # 1. 自动对比 delta_yaw = 0° 与 90° 两种水平摆放，选用长宽形变更小的朝向
    def _eval_orientation(swap_xy: bool) -> tuple[float, float, float, float, float]:
        eff_tw, eff_td = (td, tw) if swap_xy else (tw, td)
        sx_r = eff_tw / aw
        sy_r = eff_td / ad
        sz_r = th / ah
        # 基准等比缩放采用三轴几何平均
        s_base = (sx_r * sy_r * sz_r) ** (1.0 / 3.0)
        lo, hi = s_base / max_dist, s_base * max_dist
        sx = max(0.05, min(25.0, max(lo, min(hi, sx_r))))
        sy = max(0.05, min(25.0, max(lo, min(hi, sy_r))))
        sz = max(0.05, min(25.0, max(lo, min(hi, sz_r))))
        # 形变代价：三轴相对原始需求偏离 + 各轴互异度
        err = (
            abs(math.log(max(1e-3, (sx * aw) / eff_tw)))
            + abs(math.log(max(1e-3, (sy * ad) / eff_td)))
            + abs(math.log(max(1e-3, (sz * ah) / th)))
            + 0.25 * (max(sx, sy, sz) / max(1e-3, min(sx, sy, sz)) - 1.0)
        )
        return (err, sx, sy, sz, 90.0 if swap_xy else 0.0)

    c0 = _eval_orientation(False)
    c90 = _eval_orientation(True)
    _, sx, sy, sz, delta_yaw = c0 if c0[0] <= c90[0] else c90
    final_yaw = float(target_yaw_deg) + delta_yaw

    # 2. 精确补偿资产本地偏心 Pivot（X/Y 几何中心 + Z 底面严丝合缝贴合 target_bot_z）
    lcx = 0.5 * (bmin[0] + bmax[0]) * sx
    lcy = 0.5 * (bmin[1] + bmax[1]) * sy
    local_min_z = bmin[2] * sz

    rad = math.radians(final_yaw)
    cos_y, sin_y = math.cos(rad), math.sin(rad)
    rot_cx = lcx * cos_y - lcy * sin_y
    rot_cy = lcx * sin_y + lcy * cos_y

    target_bot_z = tz - th * 0.5
    world_x = tx - rot_cx
    world_y = ty - rot_cy
    world_z = target_bot_z - local_min_z

    final_size = [aw * sx, ad * sy, ah * sz]
    distortion = round(max(sx, sy, sz) / max(1e-4, min(sx, sy, sz)), 3)

    return {
        "location": [_r(world_x), _r(world_y), _r(world_z)],
        "rotation_pyr": [0.0, _r(final_yaw), 0.0],
        "scale": [_r(sx, 4), _r(sy, 4), _r(sz, 4)],
        "fitted_size_cm": [_r(final_size[0]), _r(final_size[1]), _r(final_size[2])],
        "delta_yaw_deg": delta_yaw,
        "distortion_ratio": distortion,
        "expected_bottom_z_cm": _r(target_bot_z),
    }


def search_asset_catalog(
    catalog: Mapping[str, Any],
    query: str,
    *,
    target_size_cm: Sequence[float] | None = None,
    asset_class: str = "StaticMesh",
    top_k: int = 5,
    min_score: float = 0.25,
    max_aspect_distortion: float = 1.45,
) -> list[dict[str, Any]]:
    """基于中英双语语义词典 + 包围盒体积/长宽比相似度，离线毫秒级检索 Top-K 真实资产。"""
    concepts = expand_bilingual_query_concepts(query)
    if not concepts:
        return []
    assets = list(catalog.get("assets") or [])
    want_cls = str(asset_class or "").strip().lower()
    results: list[dict[str, Any]] = []

    for rec in assets:
        rec_cls = str(rec.get("asset_class") or "").strip().lower()
        if want_cls and rec_cls != want_cls:
            continue

        name_toks = set(_tokenize_identifier(str(rec.get("asset_name") or "")))
        pkg_path = str(rec.get("package_path") or rec.get("object_path") or "")
        folder_part = pkg_path.rsplit("/", 1)[0] if "/" in pkg_path else ""
        folder_toks = set(_tokenize_identifier(folder_part))

        matched_concepts = 0
        weighted_hits = 0.0
        matched_terms: list[str] = []

        for cset in concepts:
            hit_name = sorted(name_toks & cset)
            hit_folder = sorted(folder_toks & cset)
            if hit_name:
                matched_concepts += 1
                weighted_hits += 1.0
                matched_terms.extend(hit_name[:2])
            elif hit_folder:
                matched_concepts += 1
                weighted_hits += 0.55
                matched_terms.extend(hit_folder[:1])

        if matched_concepts == 0:
            continue

        # 语义分：兼顾查询概念覆盖率与名称精准集中度
        coverage = weighted_hits / float(len(concepts))
        # 名称本身命中词汇占总有效词数的比例（避免巨长堆砌关键词文件名占便宜）
        precision_bonus = min(0.18, 0.18 * (matched_concepts / float(max(1, len(name_toks)))))
        semantic_score = min(1.0, round(0.84 * coverage + precision_bonus, 4))

        # 跨品类防串台保护：显式标注为 sandbag 的专属沙袋资产绝不能用于替换非沙袋查询（如混凝土掩体）
        query_low = str(query or "").lower()
        asset_low = str(rec.get("asset_name") or "").lower()
        if any(sk in asset_low for sk in ("sandbag", "沙袋", "麻袋")) and not any(
            k in query_low for k in ("sandbag", "沙袋", "麻袋", "sack", "berm")
        ):
            continue

        if target_size_cm is not None and len(target_size_cm) >= 3:
            size_score = _compute_size_similarity(rec.get("size_cm"), target_size_cm)
            total_score = round(0.72 * semantic_score + 0.28 * size_score, 4)
        else:
            size_score = 1.0
            total_score = semantic_score

        if total_score < float(min_score):
            continue

        item: dict[str, Any] = {
            "asset_name": str(rec.get("asset_name") or ""),
            "object_path": str(rec.get("object_path") or rec.get("package_path") or ""),
            "package_path": pkg_path,
            "asset_class": str(rec.get("asset_class") or ""),
            "score": total_score,
            "semantic_score": semantic_score,
            "size_score": size_score,
            "size_cm": list(rec.get("size_cm") or [100.0, 100.0, 100.0]),
            "bounds_min_cm": list(rec.get("bounds_min_cm") or [-50.0, -50.0, -50.0]),
            "bounds_max_cm": list(rec.get("bounds_max_cm") or [50.0, 50.0, 50.0]),
            "material_slot_count": int(rec.get("material_slot_count", 1)),
            "matched_terms": sorted(set(matched_terms)),
        }
        if target_size_cm is not None and len(target_size_cm) >= 3:
            item["fit_preview"] = compute_fit_transform(
                rec,
                target_bounds_origin_cm=(0.0, 0.0, float(target_size_cm[2]) * 0.5),
                target_size_cm=target_size_cm,
                max_aspect_distortion=max_aspect_distortion,
            )
        results.append(item)

    results.sort(key=lambda r: (r["score"], r["semantic_score"], r["size_score"], r["asset_name"]), reverse=True)
    return results[: max(1, int(top_k))]


def build_ue_asset_scan_script(
    *,
    package_paths: Sequence[str] = ("/Game",),
    asset_classes: Sequence[str] = ("StaticMesh", "Material", "MaterialInstanceConstant", "Blueprint"),
    compute_bounds: bool = True,
    max_assets: int = 1500,
    exclude_path_substrings: Sequence[str] = ("/Game/UEH_Lookdev", "/Engine/Transient"),
) -> str:
    """生成 AST 安全的 UE 5.8 AssetRegistry 资产索引扫描脚本（只读，零磁盘写盘）。"""
    paths = [str(p).strip() for p in package_paths if str(p).strip()] or ["/Game"]
    classes = [str(c).strip() for c in asset_classes if str(c).strip()]
    excludes = [str(e).strip() for e in exclude_path_substrings if str(e).strip()]
    cfg = {
        "package_paths": paths,
        "asset_classes": classes,
        "compute_bounds": bool(compute_bounds),
        "max_assets": max(1, min(10000, int(max_assets))),
        "exclude_substrings": excludes,
    }
    b64 = base64.b64encode(json.dumps(cfg, ensure_ascii=False, sort_keys=True).encode("utf-8")).decode("ascii")

    return f'''# UE5 Agent Harness AssetRegistry Catalog Scanner (Read-Only, AST-safe)
import base64
import json
import unreal

_CFG = json.loads(base64.b64decode("{b64}").decode("utf-8"))
_PATHS = list(_CFG.get("package_paths") or ["/Game"])
_WANT_CLS = set(_CFG.get("asset_classes") or ["StaticMesh"])
_DO_BOUNDS = bool(_CFG.get("compute_bounds", True))
_MAX_ASSETS = int(_CFG.get("max_assets", 1500))
_EXCLUDES = [str(x).lower() for x in (_CFG.get("exclude_substrings") or [])]

_ar = unreal.AssetRegistryHelpers.get_asset_registry()
_flt = unreal.ARFilter(package_paths=_PATHS, recursive_paths=True)
_raw_assets = list(_ar.get_assets(_flt) or [])

_items = []
for _ad in _raw_assets:
    if len(_items) >= _MAX_ASSETS:
        break
    _cls_name = str(_ad.asset_class_path.asset_name) if hasattr(_ad, "asset_class_path") else str(getattr(_ad, "asset_class", ""))
    if _WANT_CLS and _cls_name not in _WANT_CLS:
        continue
    _pkg_name = str(_ad.package_name)
    _asset_name = str(_ad.asset_name)
    _low_pkg = _pkg_name.lower()
    if any(ex in _low_pkg for ex in _EXCLUDES):
        continue
    _obj_path = _pkg_name + "." + _asset_name
    _rec = {{
        "asset_name": _asset_name,
        "package_path": _pkg_name,
        "object_path": _obj_path,
        "asset_class": _cls_name,
        "material_slot_count": 0,
    }}
    if _cls_name == "StaticMesh" and _DO_BOUNDS:
        try:
            _mesh = _ad.get_asset()
            if _mesh is not None and hasattr(_mesh, "get_bounding_box"):
                _bb = _mesh.get_bounding_box()
                _bmin = [round(float(_bb.min.x), 2), round(float(_bb.min.y), 2), round(float(_bb.min.z), 2)]
                _bmax = [round(float(_bb.max.x), 2), round(float(_bb.max.y), 2), round(float(_bb.max.z), 2)]
                _rec["bounds_min_cm"] = _bmin
                _rec["bounds_max_cm"] = _bmax
                _rec["size_cm"] = [
                    round(max(0.0, _bmax[0] - _bmin[0]), 2),
                    round(max(0.0, _bmax[1] - _bmin[1]), 2),
                    round(max(0.0, _bmax[2] - _bmin[2]), 2),
                ]
                _rec["pivot_bottom_z_offset_cm"] = round(-_bmin[2], 2)
                if hasattr(_mesh, "static_materials"):
                    _rec["material_slot_count"] = len(list(_mesh.static_materials))
        except Exception:
            pass
    _items.append(_rec)

_out = {{
    "ok": True,
    "package_paths": _PATHS,
    "scanned_total_raw": len(_raw_assets),
    "asset_count": len(_items),
    "assets": _items,
}}
if "RESULT" in globals() and isinstance(RESULT, dict):
    RESULT.update(_out)
print("UEH_ASSET_CATALOG:" + json.dumps(_out, ensure_ascii=False))
'''


def create_asset_catalog(scan_result: Mapping[str, Any]) -> dict[str, Any]:
    """将 UE 扫描输出规范化为可持久化缓存的 AssetCatalog JSON 结构。"""
    assets = list(scan_result.get("assets") or [])
    by_class: dict[str, int] = {}
    for item in assets:
        cname = str(item.get("asset_class") or "Unknown")
        by_class[cname] = by_class.get(cname, 0) + 1
    return {
        "version": 1,
        "scanned_at_utc": datetime.now(timezone.utc).isoformat(),
        "package_paths": list(scan_result.get("package_paths") or []),
        "asset_count": len(assets),
        "counts_by_class": by_class,
        "assets": assets,
    }


def plan_asset_replacements(
    manifest_or_actors: Mapping[str, Any] | Sequence[Mapping[str, Any]],
    catalog: Mapping[str, Any],
    *,
    min_confidence: float = 0.55,
    max_aspect_distortion: float = 1.45,
    only_tiers: Sequence[str] = ("protected",),
) -> dict[str, Any]:
    """为指定锁清单/Actor 快照离线规划真实资产替换表（支持 dry-run 审核 + 未命中自动降级雕塑清单）。"""
    if isinstance(manifest_or_actors, Mapping):
        entries = list(manifest_or_actors.get("entries") or manifest_or_actors.get("actors") or [])
    else:
        entries = list(manifest_or_actors)

    tier_set = {str(t).strip().lower() for t in only_tiers}
    matched_plans: list[dict[str, Any]] = []
    fallback_labels: list[dict[str, Any]] = []
    skipped_joints: list[str] = []

    for rec in entries:
        tier = str(rec.get("lock_tier") or "").strip().lower()
        cls_name = str(rec.get("class_name") or rec.get("actor_class") or "")
        if tier not in tier_set or cls_name not in ("StaticMeshActor", "DynamicMeshActor"):
            continue
        label = str(rec.get("label") or "")
        tags = [str(t) for t in (rec.get("tags") or [])]
        low = (label + " " + " ".join(tags)).lower()

        # 折线沙袋拐角占位小圆柱无需重复替换，直接随主体隐藏即可
        if "_cjoint" in low:
            skipped_joints.append(label)
            continue

        # 组合成用于语义检索的描述字符串（标签里的中文自定义语义 + Actor 名称）
        semantic_tags = [
            t
            for t in tags
            if not t.startswith("UEH_") and t not in ("Floor", "SlabCutout", "StairStep", "Railing")
        ]
        query_text = " ".join([label, *semantic_tags]).strip()

        # 基于局部 scale 优先恢复真实未受旋转膨胀的段尺寸（若无 scale 则回退 bounds_extent * 2）
        scl = rec.get("scale")
        ext = rec.get("bounds_extent") or [50.0, 50.0, 50.0]
        rot = rec.get("rotation") or [0.0, 0.0, 0.0]
        org = rec.get("bounds_origin") or rec.get("location") or [0.0, 0.0, 0.0]
        yaw = float(rot[1]) if len(rot) >= 2 else 0.0

        if cls_name == "StaticMeshActor" and scl and len(scl) >= 3 and (abs(yaw % 90.0) > 2.0):
            target_size = [
                max(10.0, abs(float(scl[0])) * 100.0),
                max(10.0, abs(float(scl[1])) * 100.0),
                max(10.0, abs(float(scl[2])) * 100.0),
            ]
        else:
            target_size = [
                max(10.0, abs(float(ext[0])) * 2.0),
                max(10.0, abs(float(ext[1])) * 2.0),
                max(10.0, abs(float(ext[2])) * 2.0),
            ]

        cands = search_asset_catalog(
            catalog,
            query_text,
            target_size_cm=target_size,
            asset_class="StaticMesh",
            top_k=3,
            min_score=min_confidence,
            max_aspect_distortion=max_aspect_distortion,
        )
        if not cands:
            fallback_labels.append(
                {
                    "label": label,
                    "query": query_text,
                    "target_size_cm": [_r(v) for v in target_size],
                    "reason": "NO_CANDIDATE_ABOVE_CONFIDENCE",
                }
            )
            continue

        best = cands[0]
        fit = compute_fit_transform(
            best,
            target_bounds_origin_cm=org,
            target_size_cm=target_size,
            target_yaw_deg=yaw,
            max_aspect_distortion=max_aspect_distortion,
        )
        matched_plans.append(
            {
                "source_label": label,
                "source_path": str(rec.get("path") or ""),
                "query": query_text,
                "target_bounds_origin_cm": [_r(v) for v in org[:3]],
                "target_size_cm": [_r(v) for v in target_size],
                "asset_name": best["asset_name"],
                "asset_object_path": best["object_path"],
                "score": best["score"],
                "semantic_score": best["semantic_score"],
                "size_score": best["size_score"],
                "matched_terms": best["matched_terms"],
                "transform": fit,
                "alternatives": [
                    {"asset_name": c["asset_name"], "object_path": c["object_path"], "score": c["score"]}
                    for c in cands[1:]
                ],
            }
        )

    return {
        "min_confidence": float(min_confidence),
        "max_aspect_distortion": float(max_aspect_distortion),
        "matched_count": len(matched_plans),
        "fallback_to_sculpt_count": len(fallback_labels),
        "skipped_joint_count": len(skipped_joints),
        "matched_labels": [m["source_label"] for m in matched_plans],
        "replacements": matched_plans,
        "fallback_to_sculpt": fallback_labels,
        "skipped_joints": skipped_joints,
    }


def build_ue_asset_replace_script(
    plan: Mapping[str, Any],
    *,
    origin_cm: Sequence[float],
    zone_half_xy_cm: float = 1900.0,
    prefix: str = "",
    clean_previous_replaced: bool = True,
) -> str:
    """生成 AST 安全的 UE 5.8 真实资产原地贴地替换脚本（原白模退为无碰撞隐藏蓝图代理，0% 篡改 locked 件）。"""
    ox, oy, oz = [float(v) for v in (origin_cm if len(origin_cm) == 3 else (0.0, 0.0, 0.0))]
    cfg = {
        "origin_cm": [ox, oy, oz],
        "zone_half_xy_cm": max(200.0, float(zone_half_xy_cm)),
        "prefix": str(prefix or "").strip(),
        "clean_previous_replaced": bool(clean_previous_replaced),
        "replacements": list(plan.get("replacements") or []),
        "skipped_joints": list(plan.get("skipped_joints") or []),
    }
    b64 = base64.b64encode(json.dumps(cfg, ensure_ascii=False, sort_keys=True).encode("utf-8")).decode("ascii")

    return f'''# UE5 Agent Harness Smart Asset Replacement (AST-safe, UE 5.8 EditorActorSubsystem, no disk save)
import base64
import json
import unreal

_CFG = json.loads(base64.b64decode("{b64}").decode("utf-8"))
_OX, _OY, _OZ = [float(v) for v in _CFG["origin_cm"]]
_HALF = float(_CFG["zone_half_xy_cm"])
_PREFIX = str(_CFG.get("prefix") or "").strip()
_STUDIO_TAG = ("UEH_Studio_" + _PREFIX) if _PREFIX else ""
_CLEAN_PREV = bool(_CFG.get("clean_previous_replaced", True))
_PLANS = list(_CFG.get("replacements") or [])
_SKIP_JOINTS = set(_CFG.get("skipped_joints") or [])

_actor_sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)

def _set_proxy_hidden(actor, hide_flag):
    try:
        if hasattr(actor, "set_is_temporarily_hidden_in_editor"):
            actor.set_is_temporarily_hidden_in_editor(bool(hide_flag))
    except Exception:
        pass
    try:
        if hasattr(actor, "set_actor_hidden_in_game"):
            actor.set_actor_hidden_in_game(bool(hide_flag))
    except Exception:
        pass
    try:
        if hasattr(actor, "set_actor_enable_collision"):
            actor.set_actor_enable_collision(not bool(hide_flag))
    except Exception:
        pass
    try:
        tags = [str(t) for t in getattr(actor, "tags", [])]
        if hide_flag and "UEH_SculptedAnchor" not in tags:
            tags.append("UEH_SculptedAnchor")
            actor.tags = tags
        elif (not hide_flag) and "UEH_SculptedAnchor" in tags:
            tags = [t for t in tags if t != "UEH_SculptedAnchor"]
            actor.tags = tags
    except Exception:
        pass

_cleaned = 0
_replaced = []
_failed = []
_hidden_joints = 0

with unreal.ScopedEditorTransaction("UEH Smart Asset Replace"):
    _all = list(_actor_sub.get_all_level_actors() or [])
    _by_label = {{}}
    _by_path = {{}}

    for _a in _all:
        if _a is None:
            continue
        _loc = _a.get_actor_location()
        if abs(float(_loc.x) - _OX) > _HALF or abs(float(_loc.y) - _OY) > _HALF:
            continue
        _tags = [str(t) for t in getattr(_a, "tags", [])]
        if _CLEAN_PREV and "UEH_AssetReplaced" in _tags:
            if not _PREFIX or _STUDIO_TAG in _tags or str(_a.get_actor_label()).startswith(_PREFIX):
                _actor_sub.destroy_actor(_a)
                _cleaned += 1
                continue
        _lbl = str(_a.get_actor_label())
        _pth = str(_a.get_path_name())
        _by_label[_lbl] = _a
        _by_path[_pth] = _a

    _pfx = (_PREFIX + "_") if _PREFIX else "UEH_"
    for _idx, _item in enumerate(_PLANS):
        _src_lbl = str(_item.get("source_label") or "")
        _src_pth = str(_item.get("source_path") or "")
        _src_actor = _by_path.get(_src_pth) or _by_label.get(_src_lbl)
        if _src_actor is None:
            _failed.append({{"source_label": _src_lbl, "reason": "SOURCE_ACTOR_NOT_FOUND"}})
            continue
        # 绝不替换任何 locked 结构件
        _src_tags = [str(t) for t in getattr(_src_actor, "tags", [])]
        if "UEH_Lock_locked" in _src_tags:
            _failed.append({{"source_label": _src_lbl, "reason": "REFUSED_LOCKED_ACTOR"}})
            continue

        _asset_path = str(_item.get("asset_object_path") or "")
        _mesh = unreal.EditorAssetLibrary.load_asset(_asset_path)
        if _mesh is None and "." in _asset_path:
            _mesh = unreal.EditorAssetLibrary.load_asset(_asset_path.split(".", 1)[0])
        if _mesh is None:
            _failed.append({{"source_label": _src_lbl, "asset_object_path": _asset_path, "reason": "ASSET_LOAD_FAILED"}})
            continue

        _tf = _item.get("transform") or {{}}
        _loc_v = _tf.get("location") or [0.0, 0.0, 0.0]
        _rot_v = _tf.get("rotation_pyr") or [0.0, 0.0, 0.0]
        _scl_v = _tf.get("scale") or [1.0, 1.0, 1.0]

        _new_act = _actor_sub.spawn_actor_from_class(
            unreal.StaticMeshActor,
            unreal.Vector(float(_loc_v[0]), float(_loc_v[1]), float(_loc_v[2])),
            unreal.Rotator(pitch=float(_rot_v[0]), yaw=float(_rot_v[1]), roll=float(_rot_v[2])),
        )
        if _new_act is None:
            _failed.append({{"source_label": _src_lbl, "reason": "SPAWN_FAILED"}})
            continue

        _asset_name = str(_item.get("asset_name") or "Mesh")
        _new_act.set_actor_label(f"{{_pfx}}Asset_{{_asset_name}}_{{_idx}}")
        _smc = _new_act.static_mesh_component
        _smc.set_static_mesh(_mesh)
        _new_act.set_actor_scale3d(unreal.Vector(float(_scl_v[0]), float(_scl_v[1]), float(_scl_v[2])))

        _new_tags = [
            "UEH_RefineDetail",
            "UEH_AssetReplaced",
            "UEH_SculptedPart",
            "UEH_Lock_editable",
            "UEH_Role_prop_detail",
            "UEH_RefineFor_" + _src_lbl,
            "UEH_SourceAsset_" + _asset_name,
        ]
        if _STUDIO_TAG:
            _new_tags.append(_STUDIO_TAG)
        # 继承原语义角色标签（便于 QA 聚合掩体高度检查）
        for _t in _src_tags:
            if _t.startswith("UEH_Role_") or any(k in _t.lower() for k in ("cover", "sandbag", "掩体", "沙袋")):
                if _t not in _new_tags:
                    _new_tags.append(_t)
        _new_act.tags = _new_tags

        # 将原白模退为无碰撞隐藏蓝图代理
        _set_proxy_hidden(_src_actor, True)
        _org_n, _ext_n = _new_act.get_actor_bounds(False)
        _replaced.append({{
            "source_label": _src_lbl,
            "new_label": str(_new_act.get_actor_label()),
            "asset_object_path": _asset_path,
            "score": _item.get("score"),
            "actual_bottom_z_cm": round(float(_org_n.z) - float(_ext_n.z), 2),
            "expected_bottom_z_cm": _tf.get("expected_bottom_z_cm"),
            "bottom_z_error_cm": round(abs((float(_org_n.z) - float(_ext_n.z)) - float(_tf.get("expected_bottom_z_cm", 0.0))), 2),
        }})

    for _j_lbl in _SKIP_JOINTS:
        _ja = _by_label.get(_j_lbl)
        if _ja is not None:
            _set_proxy_hidden(_ja, True)
            _hidden_joints += 1

_out = {{
    "ok": True,
    "origin_cm": [_OX, _OY, _OZ],
    "cleaned_previous": _cleaned,
    "replaced_count": len(_replaced),
    "failed_count": len(_failed),
    "hidden_joints": _hidden_joints,
    "replaced": _replaced,
    "failed": _failed,
}}
if "RESULT" in globals() and isinstance(RESULT, dict):
    RESULT.update(_out)
print("UEH_ASSET_REPLACE:" + json.dumps(_out, ensure_ascii=False))
'''
