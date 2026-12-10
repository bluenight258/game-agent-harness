"""测试 gah_ir.frames 中 IR 与 UE 坐标、尺寸及偏航角的双向换算与零引擎导入约束。"""

from __future__ import annotations

import ast
import math
from pathlib import Path
import random

from gah_ir.frames import (
    Vec3,
    ir_to_ue_extent,
    ir_to_ue_point,
    ir_to_ue_yaw_deg,
    ue_to_ir_extent,
    ue_to_ir_point,
    ue_to_ir_yaw_deg,
)


def close(a: Vec3, b: Vec3) -> bool:
    """判断两个三维向量的各分量是否在绝对容差 1e-9 内近似相等。"""
    return all(math.isclose(x, y, abs_tol=1e-9) for x, y in zip(a, b))


def test_semantic_directions() -> None:
    """验证 IR 语义主方向（前方 -Z、右方 +X、上方 +Y）正确映射到 UE 坐标系（+X、+Y、+Z，厘米）。"""
    assert close(ir_to_ue_point((0, 0, -1)), (100, 0, 0))   # IR 前方 -> UE +X 前方
    assert close(ir_to_ue_point((1, 0, 0)), (0, 100, 0))    # IR 右方 -> UE +Y 右方
    assert close(ir_to_ue_point((0, 1, 0)), (0, 0, 100))    # IR 上方 -> UE +Z 上方


def test_pinned_example() -> None:
    """验证固定样例点 (1, 2, 3) 的位置换算（Z 轴取负）与尺寸换算（只换轴与单位、不取负）。"""
    assert close(ir_to_ue_point((1, 2, 3)), (-300, 100, 200))
    assert close(ir_to_ue_extent((1, 2, 3)), (300, 100, 200))


def test_yaw_left_turn_maps_to_negative_ue_yaw() -> None:
    """验证 IR 左转正偏航角映射为 UE 负偏航角，且 180 度映射后仍落在右闭端点 180.0。"""
    assert math.isclose(ir_to_ue_yaw_deg(90.0), -90.0)
    assert math.isclose(ir_to_ue_yaw_deg(180.0), 180.0)


def test_round_trip_random() -> None:
    """验证 1000 组随机坐标与随机偏航角在 IR 与 UE 之间双向换算的往返一致性。"""
    rng = random.Random(7)
    for _ in range(1000):
        p = (rng.uniform(-500, 500), rng.uniform(-500, 500), rng.uniform(-500, 500))
        assert close(ue_to_ir_point(ir_to_ue_point(p)), p)
        y = rng.uniform(-180, 180)
        assert math.isclose(ue_to_ir_yaw_deg(ir_to_ue_yaw_deg(y)), y, abs_tol=1e-9) or math.isclose(
            abs(y), 180.0
        )


def test_extent_inverse_and_round_trip() -> None:
    """验证 UE 到 IR 尺寸逆换算固定样例及随机尺寸双向往返一致性。"""
    assert ue_to_ir_extent((300, 100, 200)) == (1.0, 2.0, 3.0)
    assert close(ue_to_ir_extent((300, 100, 200)), (1.0, 2.0, 3.0))

    rng = random.Random(42)
    for _ in range(200):
        ext = (rng.uniform(0.01, 500.0), rng.uniform(0.01, 500.0), rng.uniform(0.01, 500.0))
        assert close(ue_to_ir_extent(ir_to_ue_extent(ext)), ext)


def test_yaw_boundary_normalization() -> None:
    """验证偏航角边界值（-180、0、-0、180、360、-270、270、540）严格归一化到 (-180.0, 180.0] 且无 -0.0。"""
    cases = [
        (-180.0, 180.0),
        (180.0, 180.0),
        (0.0, 0.0),
        (-0.0, 0.0),
        (360.0, 0.0),
        (-360.0, 0.0),
        (-270.0, -90.0),
        (270.0, 90.0),
        (540.0, 180.0),
        (-540.0, 180.0),
    ]
    for raw_yaw, expected in cases:
        ue_yaw = ir_to_ue_yaw_deg(raw_yaw)
        ir_yaw = ue_to_ir_yaw_deg(raw_yaw)
        assert -180.0 < ue_yaw <= 180.0
        assert -180.0 < ir_yaw <= 180.0
        assert math.isclose(ue_yaw, expected, abs_tol=1e-12)
        assert math.isclose(ir_yaw, expected, abs_tol=1e-12)
        if expected == 0.0:
            assert math.copysign(1.0, ue_yaw) == 1.0
            assert math.copysign(1.0, ir_yaw) == 1.0


def test_point_zero_sign_cleaned() -> None:
    """验证点坐标与尺寸换算遇到零分量时不产生负零 (-0.0)。"""
    ue_pt = ir_to_ue_point((1.0, 2.0, 0.0))
    assert ue_pt == (0.0, 100.0, 200.0)
    assert math.copysign(1.0, ue_pt[0]) == 1.0

    ir_pt = ue_to_ir_point((0.0, 100.0, 200.0))
    assert ir_pt == (1.0, 2.0, 0.0)
    assert math.copysign(1.0, ir_pt[2]) == 1.0


def test_gah_ir_zero_engine_imports() -> None:
    """静态扫描 gah_ir 源码，确保严禁导入 ue_harness、godot_harness 等引擎包。"""
    gah_ir_src = Path(__file__).resolve().parents[1] / "src" / "gah_ir"
    forbidden_roots = {"ue_harness", "godot_harness", "gah_ue", "gah_godot", "unreal"}
    py_files = sorted(gah_ir_src.rglob("*.py"))
    assert py_files, "未找到 gah_ir Python 源文件"

    for py_file in py_files:
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root = alias.name.split(".")[0]
                    assert root not in forbidden_roots, f"{py_file} 违规导入引擎模块 {alias.name}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                root = node.module.split(".")[0]
                assert root not in forbidden_roots, f"{py_file} 违规导入引擎模块 {node.module}"
