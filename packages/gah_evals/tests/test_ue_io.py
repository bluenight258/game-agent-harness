"""UE 观测值导出脚本生成与 IR 观测值换算（`gah_evals.modality.ue_io`）单元测试。"""

from __future__ import annotations

import ast
import json
import math
from pathlib import Path
import sys
import types
from typing import Any

import pytest

import gah_evals.modality as modality_pkg
from gah_evals.modality.metrics import compute_layout_fidelity, compute_lock_audit
from gah_evals.modality.scene_spec import ElementSpec, SceneSpec
from gah_evals.modality.ue_io import build_ue_actor_dump_script, observed_from_ue_dump

TESTS_DIR = Path(__file__).resolve().parent
PKG_ROOT = TESTS_DIR.parent
SAMPLE_DUMP_PATH = TESTS_DIR / "fixtures" / "ue_dump_sample.json"


def test_dump_script_passes_ue_ast_rules() -> None:
    """生成的 UE Actor 导出脚本必须零禁用 API、零落盘保存，并 100% 通过 SchemaValidator AST 预检。"""
    from ue_harness.gateway.schema_validator import SchemaValidator
    from ue_harness.models import ToolCallRequest

    validator = SchemaValidator()
    for prefix in ("Vault", "Tingyu_Courtyard_01", "听雨轩分区"):
        code = build_ue_actor_dump_script(prefix)
        assert "EditorLevelLibrary" not in code and "EditorActorSubsystem" in code
        assert "save_asset" not in code
        assert "save_current_level" not in code
        assert "save_all_dirty_levels" not in code
        assert ".uasset" not in code
        assert ".umap" not in code
        # prefix 必须经 base64 JSON 注入，不得直接裸拼进源码字面量
        assert f'"{prefix}"' not in code and f"'{prefix}'" not in code

        validator.validate(
            ToolCallRequest(
                call_id=f"test_ue_dump_ast_{prefix}",
                tool_name="execute_python",
                toolset="python_exec",
                arguments={"code": code},
            )
        )

    with pytest.raises(TypeError):
        build_ue_actor_dump_script(123)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        build_ue_actor_dump_script("   ")


def test_observed_conversion_uses_full_extent_and_ir_frame() -> None:
    """UE 半尺寸须先乘 2 转为全尺寸，再按 IR 右手米制坐标系换算位置、尺寸与偏航角。"""
    dump = {
        "actors": [
            {
                "label": "UEH_Vault_wall_n",
                "class": "StaticMeshActor",
                "tags": ["UEH_Studio", "UEH_Studio_Vault"],
                "location_cm": [-300, 100, 200],
                "rotation_deg": [0, -90, 0],
                "bounds_extent_cm": [150, 50, 100],
            }
        ]
    }
    (e,) = observed_from_ue_dump(dump, role_by_label={"UEH_Vault_wall_n": "wall"})
    assert e.position_m == (1.0, 2.0, 3.0)
    assert e.extent_m == (1.0, 2.0, 3.0)
    assert e.yaw_deg == 90.0


def _make_fake_unreal_env(actors: list[Any]) -> types.ModuleType:
    """构造最小化 UE 5.8 Python `unreal` 仿真模块，用于验证导出脚本的过滤与局部半尺寸提取逻辑。"""
    mod = types.ModuleType("unreal")

    class _EditorActorSubsystem:
        def get_all_level_actors(self) -> list[Any]:
            return list(actors)

    class _GeometryScriptMeshQueries:
        @staticmethod
        def get_mesh_bounding_box(dyn_mesh: Any) -> Any:
            return dyn_mesh.local_box

    sub_instance = _EditorActorSubsystem()
    mod.EditorActorSubsystem = _EditorActorSubsystem  # type: ignore[attr-defined]
    mod.GeometryScript_MeshQueries = _GeometryScriptMeshQueries  # type: ignore[attr-defined]
    mod.get_editor_subsystem = lambda cls: sub_instance if cls is _EditorActorSubsystem else None  # type: ignore[attr-defined]
    return mod


def _make_fake_actor(
    *,
    label: str,
    cls_name: str,
    tags: list[str],
    loc: tuple[float, float, float] = (0.0, 0.0, 0.0),
    rot: tuple[float, float, float] = (0.0, 0.0, 0.0),
    scale: tuple[float, float, float] = (1.0, 1.0, 1.0),
    local_half_unscaled: tuple[float, float, float] | None = (50.0, 50.0, 50.0),
    mesh_mode: str = "static",
    mesh_path: str = "/Engine/BasicShapes/Cube",
) -> Any:
    """构造带世界旋转 AABB 膨胀特征的仿真 Actor，验证导出脚本能否准确还原自身局部半尺寸。"""

    class _Vec:
        def __init__(self, x: float, y: float, z: float) -> None:
            self.x, self.y, self.z = float(x), float(y), float(z)

    class _Rot:
        def __init__(self, pitch: float, yaw: float, roll: float) -> None:
            self.pitch, self.yaw, self.roll = float(pitch), float(yaw), float(roll)

    class _Box:
        def __init__(self, hx: float, hy: float, hz: float) -> None:
            self.min = _Vec(-hx, -hy, -hz)
            self.max = _Vec(hx, hy, hz)

    class _ClassObj:
        def get_name(self) -> str:
            return cls_name

    class _StaticMesh:
        def get_bounding_box(self) -> _Box:
            assert local_half_unscaled is not None
            return _Box(*local_half_unscaled)

        def get_path_name(self) -> str:
            return mesh_path

    class _StaticMeshComp:
        def __init__(self) -> None:
            self.static_mesh = _StaticMesh()

    class _DynMesh:
        def __init__(self) -> None:
            assert local_half_unscaled is not None
            self.local_box = _Box(*local_half_unscaled)

    class _DynMeshComp:
        def get_dynamic_mesh(self) -> _DynMesh:
            return _DynMesh()

    class _FakeActor:
        def __init__(self) -> None:
            self.tags = list(tags)
            if local_half_unscaled is not None and mesh_mode == "static":
                self.static_mesh_component = _StaticMeshComp()
            elif local_half_unscaled is not None and mesh_mode == "dynamic":
                self.dynamic_mesh_component = _DynMeshComp()

        def get_class(self) -> _ClassObj:
            return _ClassObj()

        def get_actor_label(self) -> str:
            return label

        def get_actor_location(self) -> _Vec:
            return _Vec(*loc)

        def get_actor_rotation(self) -> _Rot:
            return _Rot(*rot)

        def get_actor_scale3d(self) -> _Vec:
            return _Vec(*scale)

        def get_actor_bounds(self, only_colliding_components: bool = False) -> tuple[_Vec, _Vec]:
            _ = only_colliding_components
            if local_half_unscaled is None:
                return _Vec(*loc), _Vec(0.0, 0.0, 0.0)
            hx = abs(local_half_unscaled[0] * scale[0])
            hy = abs(local_half_unscaled[1] * scale[1])
            hz = abs(local_half_unscaled[2] * scale[2])
            yaw_rad = math.radians(rot[1])
            c = abs(math.cos(yaw_rad))
            s = abs(math.sin(yaw_rad))
            # 模拟 UE get_actor_bounds(False) 在旋转后返回的世界轴对齐 AABB 膨胀/交换半尺寸
            return _Vec(*loc), _Vec(c * hx + s * hy, s * hx + c * hy, hz)

    return _FakeActor()


def test_dump_script_partition_isolation_builtin_filtering_and_local_bounds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """导出脚本须保留目标分区与无标签几何 Actor，排除其他 Studio 分区、内置环境 Actor 与空 Actor，且旋转不失真。"""
    actors = [
        # 1. 目标分区旋转 45° 的 StaticMeshActor（scale=(3, 1, 2) -> 真实局部半尺寸 [150, 50, 100]）
        _make_fake_actor(
            label="UEH_Vault_cover_diag",
            cls_name="StaticMeshActor",
            tags=["UEH_Studio", "UEH_Studio_Vault", "UEH_Id_cover_diag", "UEH_Role_cover"],
            loc=(120.0, -240.0, 55.0),
            rot=(0.0, 45.0, 0.0),
            scale=(3.0, 1.0, 2.0),
            local_half_unscaled=(50.0, 50.0, 50.0),
            mesh_mode="static",
        ),
        # 2. 目标分区旋转 -90° 的 DynamicMeshActor（真实局部半尺寸 [200, 20, 180]）
        _make_fake_actor(
            label="UEH_Vault_bool_wall",
            cls_name="DynamicMeshActor",
            tags=["UEH_Studio", "UEH_Studio_Vault", "UEH_Id_bool_wall", "UEH_Role_structure"],
            loc=(-300.0, 0.0, 180.0),
            rot=(0.0, -90.0, 0.0),
            scale=(1.0, 1.0, 1.0),
            local_half_unscaled=(200.0, 20.0, 180.0),
            mesh_mode="dynamic",
        ),
        # 3. 无组件仅实现 get_actor_bounds(False) 的旋转 -90° 几何 Actor（验证逆投影兜底还原局部半尺寸）
        _make_fake_actor(
            label="Untagged_Rotated_Wall",
            cls_name="StaticMeshActor",
            tags=[],
            loc=(0.0, 500.0, 180.0),
            rot=(0.0, -90.0, 0.0),
            scale=(3.0, 1.0, 2.0),
            local_half_unscaled=(50.0, 50.0, 50.0),
            mesh_mode="bounds_only",
        ),
        # 4. 其他实验分区的 Studio Actor（必须被隔离排除）
        _make_fake_actor(
            label="UEH_Courtyard_pond_bed",
            cls_name="StaticMeshActor",
            tags=["UEH_Studio", "UEH_Studio_Courtyard", "UEH_Id_pond_bed"],
            loc=(0.0, 15000.0, -65.0),
        ),
        _make_fake_actor(
            label="UEH_Other_only_subtag",
            cls_name="StaticMeshActor",
            tags=["UEH_Studio_Other"],
            loc=(0.0, 9000.0, 50.0),
        ),
        # 5. 引擎内置环境/非结构几何 Actor 与半尺寸全 0 的空逻辑 Actor（必须全部过滤）
        _make_fake_actor(label="WorldSettings_0", cls_name="WorldSettings", tags=[]),
        _make_fake_actor(label="DefaultPhysicsVolume_0", cls_name="DefaultPhysicsVolume", tags=[]),
        _make_fake_actor(label="Brush_0", cls_name="Brush", tags=[]),
        _make_fake_actor(label="SkyAtmosphere_0", cls_name="SkyAtmosphere", tags=[]),
        _make_fake_actor(label="VolumetricCloud_0", cls_name="VolumetricCloud", tags=[]),
        _make_fake_actor(label="ExponentialHeightFog_0", cls_name="ExponentialHeightFog", tags=[]),
        _make_fake_actor(label="SkyLight_0", cls_name="SkyLight", tags=[]),
        _make_fake_actor(label="DirectionalLight_0", cls_name="DirectionalLight", tags=[]),
        _make_fake_actor(label="PlayerStart_0", cls_name="PlayerStart", tags=[]),
        _make_fake_actor(label="CameraActor_0", cls_name="CameraActor", tags=[]),
        _make_fake_actor(
            label="EmptyLogicalRoot",
            cls_name="Actor",
            tags=[],
            local_half_unscaled=None,
            mesh_mode="bounds_only",
        ),
    ]

    code = build_ue_actor_dump_script("Vault")
    fake_unreal = _make_fake_unreal_env(actors)

    # 1. 验证预置 unreal + RESULT 字典就地更新（对应 rc_python_translator，且 sys.modules 未注册 unreal）
    monkeypatch.delitem(sys.modules, "unreal", raising=False)
    prebound_result: dict[str, Any] = {}
    ns_prebound: dict[str, Any] = {"unreal": fake_unreal, "RESULT": prebound_result}
    exec(compile(code, "<test_ue_dump_prebound>", "exec"), ns_prebound, ns_prebound)
    assert prebound_result == ns_prebound["RESULT"]

    # 2. 验证未预置 unreal 与 RESULT 时通过 import unreal 导入并直接赋值 RESULT
    monkeypatch.setitem(sys.modules, "unreal", fake_unreal)
    ns_fresh: dict[str, Any] = {}
    exec(compile(code, "<test_ue_dump_fresh>", "exec"), ns_fresh, ns_fresh)
    assert ns_fresh["RESULT"] == prebound_result

    exported = prebound_result["actors"]
    assert [a["label"] for a in exported] == [
        "UEH_Vault_cover_diag",
        "UEH_Vault_bool_wall",
        "Untagged_Rotated_Wall",
    ]
    assert exported[0]["bounds_extent_cm"] == [150.0, 50.0, 100.0]
    assert exported[1]["bounds_extent_cm"] == [200.0, 20.0, 180.0]
    assert exported[2]["bounds_extent_cm"] == [150.0, 50.0, 100.0]


def test_sample_fixture_tags_origin_offset_and_metrics_alignment() -> None:
    """多 Actor 夹具须正确应用 origin_cm 偏移、提取 UEH_Id_/UEH_Role_ 标签并无缝衔接 metrics 审计。"""
    sample_dump = json.loads(SAMPLE_DUMP_PATH.read_text(encoding="utf-8"))
    origin_cm = (0.0, 15000.0, 0.0)

    observed = observed_from_ue_dump(sample_dump, origin_cm=origin_cm)
    assert len(observed) == 5
    by_id = {obs.id: obs for obs in observed}

    # 1. 带 UEH_Id_ 与 UEH_Role_ 标签的白模 Actor 精确还原为 SceneSpec 同款 IR 坐标与全尺寸
    wall_n = by_id["wall_n"]
    assert wall_n.role == "structure"
    assert wall_n.kind == "box"
    assert wall_n.position_m == (0.0, 1.85, -9.2)
    assert wall_n.extent_m == (22.4, 3.7, 0.4)
    assert wall_n.yaw_deg == 0.0

    pond = by_id["pond_bed"]
    assert pond.role == "pond"
    assert pond.position_m == (0.0, -0.65, 0.7)
    assert pond.extent_m == (8.4, 0.3, 5.4)

    pillar = by_id["pav_p_nw"]
    assert pillar.role == "pillar"
    assert pillar.kind == "cylinder"
    assert pillar.position_m == (-2.7, 2.14, -7.2)
    assert pillar.extent_m == (0.34, 3.0, 0.34)
    assert pillar.yaw_deg == 45.0

    bridge = by_id["bridge_m"]
    assert bridge.role == "bridge"
    assert bridge.position_m == (0.45, 0.04, 0.7)
    assert bridge.extent_m == (3.25, 0.16, 1.65)
    assert bridge.yaw_deg == -90.0

    # 2. 无 UEH_Id_ / UEH_Role_ 标签的自建 Actor 保留原 label 并启发式推断出 corridor 角色
    corridor = by_id["WestCorridorDeck_Custom"]
    assert corridor.role == "corridor"
    assert corridor.position_m == (-8.9, 0.12, 0.6)
    assert corridor.extent_m == (3.8, 0.24, 11.4)

    # 3. role_by_label 优先级高于 UEH_Role_ 标签（同时支持按 label 或按提取后的 id 覆盖）
    overridden = observed_from_ue_dump(
        sample_dump,
        role_by_label={"UEH_Courtyard_wall_n": "wall", "bridge_m": "custom_bridge"},
        origin_cm=origin_cm,
    )
    ov_by_id = {obs.id: obs for obs in overridden}
    assert ov_by_id["wall_n"].role == "wall"
    assert ov_by_id["bridge_m"].role == "custom_bridge"

    # 4. 与下游 Task 4 metrics (compute_lock_audit / compute_layout_fidelity) 端到端零误差闭合
    spec = SceneSpec(
        scene_id="tingyu_slice",
        title="听雨轩局部切片验算",
        elements=[
            ElementSpec(
                id="wall_n",
                role="structure",
                kind="box",
                lock="locked",
                position_m=(0.0, 1.85, -9.2),
                extent_m=(22.4, 3.7, 0.4),
                yaw_deg=0.0,
            ),
            ElementSpec(
                id="pond_bed",
                role="pond",
                kind="box",
                lock="locked",
                position_m=(0.0, -0.65, 0.7),
                extent_m=(8.4, 0.3, 5.4),
                yaw_deg=0.0,
            ),
            ElementSpec(
                id="pav_p_nw",
                role="pillar",
                kind="cylinder",
                lock="locked",
                position_m=(-2.7, 2.14, -7.2),
                extent_m=(0.34, 3.0, 0.34),
                yaw_deg=45.0,
            ),
            ElementSpec(
                id="bridge_m",
                role="bridge",
                kind="box",
                lock="protected",
                position_m=(0.45, 0.04, 0.7),
                extent_m=(3.25, 0.16, 1.65),
                yaw_deg=-90.0,
            ),
            ElementSpec(
                id="corridor_w",
                role="corridor",
                kind="box",
                lock="editable",
                position_m=(-8.9, 0.12, 0.6),
                extent_m=(3.8, 0.24, 11.4),
                yaw_deg=0.0,
            ),
        ],
        landmark_ids=["pond_bed", "pav_p_nw", "bridge_m", "corridor_w"],
        ray_checks=[],
        zones=[],
    )
    audit = compute_lock_audit(spec, observed)
    assert audit["locked_total"] == 3
    assert audit["locked_mutated"] == 0
    assert audit["locked_deleted"] == 0
    assert audit["locked_mutation_rate_pct"] == 0.0
    assert audit["protected_total"] == 1
    assert audit["protected_preserved"] == 1
    assert audit["protected_preserved_rate_pct"] == 100.0

    fidelity = compute_layout_fidelity(spec, observed)
    assert fidelity["matched_count"] == 4
    assert fidelity["gt_total"] == 4
    assert fidelity["position_rmse_m"] == 0.0
    assert fidelity["xz_rmse_m"] == 0.0
    assert fidelity["mean_footprint_iou"] == 1.0


def test_untagged_heuristic_roles_and_package_boundaries() -> None:
    """无标签 a_text/b_sketch_png 自建 Actor 的语义/几何角色推断及 PEP 562 导出与零违规导入校验。"""
    untagged_dump = {
        "actors": [
            {
                "label": "ExpA_VaultCore_Pedestal",
                "class": "StaticMeshActor",
                "tags": [],
                "location_cm": [500.0, 0.0, 135.0],
                "rotation_deg": [0.0, 0.0, 0.0],
                "bounds_extent_cm": [70.0, 70.0, 75.0],
            },
            {
                "label": "ExpA_西侧战术掩体",
                "class": "StaticMeshActor",
                "tags": [],
                "location_cm": [-110.0, -380.0, 55.0],
                "rotation_deg": [0.0, 0.0, 0.0],
                "bounds_extent_cm": [27.5, 120.0, 55.0],
            },
            {
                "label": "StaticMeshActor_101",
                "class": "StaticMeshActor",
                "tags": [],
                "location_cm": [720.0, 0.0, 250.0],
                "rotation_deg": [0.0, 0.0, 0.0],
                "bounds_extent_cm": [20.0, 920.0, 250.0],
            },
            {
                "label": "StaticMeshActor_102",
                "class": "StaticMeshActor",
                "mesh_path": "/Engine/BasicShapes/Cylinder",
                "tags": [],
                "location_cm": [250.0, -500.0, 250.0],
                "rotation_deg": [0.0, 0.0, 0.0],
                "bounds_extent_cm": [40.0, 40.0, 250.0],
            },
        ]
    }
    obs = {e.id: e for e in observed_from_ue_dump(untagged_dump)}
    assert obs["ExpA_VaultCore_Pedestal"].role == "core"
    assert obs["ExpA_西侧战术掩体"].role == "cover"
    assert obs["StaticMeshActor_101"].role == "wall"
    assert obs["StaticMeshActor_102"].role == "pillar"
    assert obs["StaticMeshActor_102"].kind == "cylinder"

    # 校验 modality.__init__ PEP 562 延迟重导出
    assert "build_ue_actor_dump_script" in modality_pkg.__all__
    assert "observed_from_ue_dump" in modality_pkg.__all__
    assert modality_pkg.build_ue_actor_dump_script is build_ue_actor_dump_script
    assert modality_pkg.observed_from_ue_dump is observed_from_ue_dump

    # AST 静态核验 ue_io.py 严禁导入 legacy_judges 或引擎运行时包
    ue_io_py = PKG_ROOT / "src" / "gah_evals" / "modality" / "ue_io.py"
    tree = ast.parse(ue_io_py.read_text(encoding="utf-8"), filename=str(ue_io_py))
    forbidden_pkgs = {"legacy_judges", "ue_harness", "godot_harness", "ue_agent_harness"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name.split(".")[0] not in forbidden_pkgs
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert node.module.split(".")[0] not in forbidden_pkgs
