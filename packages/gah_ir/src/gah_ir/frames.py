"""IR 标准坐标系与 Unreal Engine (UE) 坐标系的位置、尺寸及偏航角双向换算。

坐标系约定：
- IR 坐标系：右手系、+Y 向上、单位为米（-Z 前方、+X 右方、+Y 上方，与 Godot 3D 一致）。
- UE 坐标系：左手系、+Z 向上、单位为厘米（+X 前方、+Y 右方、+Z 上方）。
"""

from __future__ import annotations

import math

__all__ = [
    "Vec3",
    "ir_to_ue_extent",
    "ir_to_ue_point",
    "ir_to_ue_yaw_deg",
    "ue_to_ir_extent",
    "ue_to_ir_point",
    "ue_to_ir_yaw_deg",
]

Vec3 = tuple[float, float, float]

_CM_PER_M: float = 100.0


def _clean_zero(value: float) -> float:
    """将浮点负零 (-0.0) 清理为正零 (0.0)，其余值保持原双精度浮点表示。"""
    val = float(value)
    return 0.0 if val == 0.0 else val


def _normalize_yaw_deg(angle_deg: float) -> float:
    """将角度（度）严格归一化到左开右闭区间 (-180.0, 180.0]，并清理 -0.0 为 0.0。"""
    val = float(angle_deg)
    if not math.isfinite(val):
        raise ValueError(f"偏航角必须为有限实数，收到：{angle_deg!r}")
    if -180.0 < val <= 180.0:
        return 0.0 if val == 0.0 else val
    rem = math.remainder(val, 360.0)
    if rem <= -180.0:
        return 180.0
    return 0.0 if rem == 0.0 else rem


def ir_to_ue_point(p_m: Vec3) -> Vec3:
    """将 IR 位置坐标（米）换算为 UE 位置坐标（厘米）。

    换算公式：
    - UE.X = -IR.Z * 100
    - UE.Y =  IR.X * 100
    - UE.Z =  IR.Y * 100
    """
    x_m, y_m, z_m = p_m
    return (
        _clean_zero(-float(z_m) * _CM_PER_M),
        _clean_zero(float(x_m) * _CM_PER_M),
        _clean_zero(float(y_m) * _CM_PER_M),
    )


def ue_to_ir_point(p_cm: Vec3) -> Vec3:
    """将 UE 位置坐标（厘米）换算为 IR 位置坐标（米）。

    换算公式：
    - IR.X =  UE.Y / 100
    - IR.Y =  UE.Z / 100
    - IR.Z = -UE.X / 100
    """
    x_cm, y_cm, z_cm = p_cm
    return (
        _clean_zero(float(y_cm) / _CM_PER_M),
        _clean_zero(float(z_cm) / _CM_PER_M),
        _clean_zero(-float(x_cm) / _CM_PER_M),
    )


def ir_to_ue_extent(e_m: Vec3) -> Vec3:
    """将 IR 尺寸/半尺寸向量（米）换算为 UE 尺寸/半尺寸向量（厘米），只换轴与单位，不取负。

    换算公式：
    - UE.X = IR.Z * 100
    - UE.Y = IR.X * 100
    - UE.Z = IR.Y * 100
    """
    ex_m, ey_m, ez_m = e_m
    return (
        _clean_zero(float(ez_m) * _CM_PER_M),
        _clean_zero(float(ex_m) * _CM_PER_M),
        _clean_zero(float(ey_m) * _CM_PER_M),
    )


def ue_to_ir_extent(e_cm: Vec3) -> Vec3:
    """将 UE 尺寸/半尺寸向量（厘米）换算为 IR 尺寸/半尺寸向量（米），只换轴与单位，不取负。

    换算公式：
    - IR.X = UE.Y / 100
    - IR.Y = UE.Z / 100
    - IR.Z = UE.X / 100
    """
    ex_cm, ey_cm, ez_cm = e_cm
    return (
        _clean_zero(float(ey_cm) / _CM_PER_M),
        _clean_zero(float(ez_cm) / _CM_PER_M),
        _clean_zero(float(ex_cm) / _CM_PER_M),
    )


def ir_to_ue_yaw_deg(yaw: float) -> float:
    """将 IR 偏航角（度）换算为 UE 偏航角（度），取反并归一化到 (-180.0, 180.0]。"""
    return _normalize_yaw_deg(-float(yaw))


def ue_to_ir_yaw_deg(yaw: float) -> float:
    """将 UE 偏航角（度）换算为 IR 偏航角（度），取反并归一化到 (-180.0, 180.0]。"""
    return _normalize_yaw_deg(-float(yaw))
