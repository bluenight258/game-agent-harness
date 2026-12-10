"""引擎无关场景规格（SceneSpec）数据模型与确定性 JSON 读写实现。

坐标系约定：
- 统一采用跨引擎 IR 标准坐标系：右手系、+Y 向上、单位为米（-Z 前方、+X 右方、+Y 上方）。
- JSON 序列化固定使用键排序（sort_keys=True）、2 空格缩进、浮点数四舍五入保留 6 位小数（并清理 -0.0 为 0.0）、UTF-8 无 BOM 与 LF 换行，保证跨平台逐字节往返稳定。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
import json
import math
from pathlib import Path
from typing import Any, Literal, cast

__all__ = [
    "ElementSpec",
    "LockLevel",
    "RayCheck",
    "SceneSpec",
    "VALID_LOCKS",
    "Vec3",
    "dump_scene_spec",
    "load_scene_spec",
]

Vec3 = tuple[float, float, float]
LockLevel = Literal["locked", "protected", "editable"]
VALID_LOCKS: frozenset[str] = frozenset({"locked", "protected", "editable"})


def _round_float6(value: float | int) -> float:
    """将数值转为有限双精度浮点数，保留 6 位小数并将 -0.0 清理为 0.0。"""
    val = float(value)
    if not math.isfinite(val):
        raise ValueError(f"场景规格中的浮点数必须为有限实数，收到：{value!r}")
    rounded = round(val, 6)
    return 0.0 if rounded == 0.0 else rounded


def _norm_vec3(raw: Sequence[float | int]) -> Vec3:
    """校验并规整三维浮点向量（保留 6 位小数并清理负零）。"""
    if isinstance(raw, (str, bytes)) or len(raw) != 3:
        raise ValueError(f"三维向量必须包含恰好 3 个数值分量，收到：{raw!r}")
    return (
        _round_float6(raw[0]),
        _round_float6(raw[1]),
        _round_float6(raw[2]),
    )


def _normalize_json_value(value: Any) -> Any:
    """递归规整待序列化 JSON 结构中的所有浮点数到 6 位小数并消除 -0.0。"""
    if isinstance(value, bool) or value is None or isinstance(value, str):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return _round_float6(value)
    if isinstance(value, Mapping):
        return {str(k): _normalize_json_value(v) for k, v in value.items()}
    if isinstance(value, Sequence):
        return [_normalize_json_value(v) for v in value]
    raise TypeError(f"场景规格包含无法序列化的类型：{type(value)!r}")


@dataclass(frozen=True)
class ElementSpec:
    """单个结构或地标几何图元的引擎无关规格描述。"""

    id: str
    role: str
    kind: str
    lock: LockLevel
    position_m: Vec3
    extent_m: Vec3
    yaw_deg: float = 0.0
    params: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.lock not in VALID_LOCKS:
            raise ValueError(
                f"元素 {self.id!r} 的锁级别非法：{self.lock!r}，允许值为 {sorted(VALID_LOCKS)}"
            )
        object.__setattr__(self, "position_m", _norm_vec3(self.position_m))
        object.__setattr__(self, "extent_m", _norm_vec3(self.extent_m))
        object.__setattr__(self, "yaw_deg", _round_float6(self.yaw_deg))
        object.__setattr__(self, "params", _normalize_json_value(dict(self.params)))


@dataclass(frozen=True)
class RayCheck:
    """用于验证门洞贯通、主视线无遮挡或通道可通行性的物理射线探针规格。"""

    name: str
    start_m: Vec3
    end_m: Vec3
    expect_hit: bool
    target_id: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "start_m", _norm_vec3(self.start_m))
        object.__setattr__(self, "end_m", _norm_vec3(self.end_m))
        object.__setattr__(self, "expect_hit", bool(self.expect_hit))


@dataclass
class SceneSpec:
    """跨引擎完整场景真值与白模结构规格。"""

    scene_id: str
    title: str
    elements: list[ElementSpec]
    landmark_ids: list[str]
    ray_checks: list[RayCheck]
    zones: list[dict[str, Any]] = field(default_factory=list)


def _scene_spec_to_dict(spec: SceneSpec) -> dict[str, Any]:
    """将 SceneSpec 实例转换为可进行确定性 JSON 序列化的纯字典结构。"""
    raw_doc: dict[str, Any] = {
        "scene_id": str(spec.scene_id),
        "title": str(spec.title),
        "elements": [
            {
                "id": str(e.id),
                "role": str(e.role),
                "kind": str(e.kind),
                "lock": str(e.lock),
                "position_m": list(e.position_m),
                "extent_m": list(e.extent_m),
                "yaw_deg": _round_float6(e.yaw_deg),
                "params": dict(e.params),
            }
            for e in spec.elements
        ],
        "landmark_ids": [str(lid) for lid in spec.landmark_ids],
        "ray_checks": [
            {
                "name": str(r.name),
                "start_m": list(r.start_m),
                "end_m": list(r.end_m),
                "expect_hit": bool(r.expect_hit),
                "target_id": str(r.target_id) if r.target_id is not None else None,
            }
            for r in spec.ray_checks
        ],
        "zones": [dict(z) for z in spec.zones],
    }
    return cast(dict[str, Any], _normalize_json_value(raw_doc))


def dump_scene_spec(spec: SceneSpec, path: Path) -> None:
    """将 SceneSpec 以排序键、缩进 2、6 位小数、UTF-8 无 BOM 与纯 LF 格式写出至文件。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = _scene_spec_to_dict(spec)
    rendered = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    target.write_bytes(rendered.encode("utf-8"))


def load_scene_spec(path: Path) -> SceneSpec:
    """从 JSON 文件加载并校验构建 SceneSpec 实例。"""
    source = Path(path)
    doc = json.loads(source.read_text(encoding="utf-8"))
    if not isinstance(doc, Mapping):
        raise ValueError(f"场景规格文件顶层必须为 JSON 对象：{source}")

    elements: list[ElementSpec] = []
    for raw_elem in doc.get("elements") or []:
        lock_str = str(raw_elem["lock"])
        if lock_str not in VALID_LOCKS:
            raise ValueError(f"场景规格包含非法锁级别 {lock_str!r}：{source}")
        elements.append(
            ElementSpec(
                id=str(raw_elem["id"]),
                role=str(raw_elem["role"]),
                kind=str(raw_elem["kind"]),
                lock=cast(LockLevel, lock_str),
                position_m=_norm_vec3(raw_elem["position_m"]),
                extent_m=_norm_vec3(raw_elem["extent_m"]),
                yaw_deg=_round_float6(raw_elem.get("yaw_deg", 0.0)),
                params=dict(raw_elem.get("params") or {}),
            )
        )

    ray_checks: list[RayCheck] = []
    for raw_ray in doc.get("ray_checks") or []:
        raw_target = raw_ray.get("target_id")
        ray_checks.append(
            RayCheck(
                name=str(raw_ray["name"]),
                start_m=_norm_vec3(raw_ray["start_m"]),
                end_m=_norm_vec3(raw_ray["end_m"]),
                expect_hit=bool(raw_ray["expect_hit"]),
                target_id=str(raw_target) if raw_target is not None else None,
            )
        )

    zones: list[dict[str, Any]] = [
        cast(dict[str, Any], _normalize_json_value(dict(z)))
        for z in (doc.get("zones") or [])
    ]

    return SceneSpec(
        scene_id=str(doc["scene_id"]),
        title=str(doc["title"]),
        elements=elements,
        landmark_ids=[str(lid) for lid in (doc.get("landmark_ids") or [])],
        ray_checks=ray_checks,
        zones=zones,
    )
