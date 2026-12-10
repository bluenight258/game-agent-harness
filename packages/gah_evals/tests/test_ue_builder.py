"""UE 白模构建脚本生成与命令行子命令（`gah_evals.modality.ue_builder`）单元测试。"""

from __future__ import annotations

import ast
import base64
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import types
from typing import Any

import pytest

import gah_evals.modality as modality_pkg
from gah_evals.modality.__main__ import main as modality_cli_main
from gah_evals.modality.metrics import compute_layout_fidelity, compute_lock_audit
from gah_evals.modality.scene_spec import ElementSpec, SceneSpec, load_scene_spec
from gah_evals.modality.ue_builder import build_ue_graybox_script, run_ue_graybox_live
from gah_evals.modality.ue_io import build_ue_actor_dump_script, observed_from_ue_dump

TESTS_DIR = Path(__file__).resolve().parent
PKG_ROOT = TESTS_DIR.parent
SCENES_DIR = PKG_ROOT / "scenes"


def _extract_b64_payload(code: str) -> dict[str, Any]:
    """从生成的 UE Python 脚本中提取并解码唯一的 Base64 JSON 配置载荷。"""
    match = re.search(r'b64decode\(\s*["\']([A-Za-z0-9+/=]+)["\']\s*\)', code)
    assert match is not None, "脚本未通过 base64.b64decode 注入配置载荷"
    raw_bytes = base64.b64decode(match.group(1))
    doc = json.loads(raw_bytes.decode("utf-8"))
    assert isinstance(doc, dict)
    return doc


def _make_fake_unreal_builder_env(
    initial_actors: list[Any] | None = None,
    *,
    enable_geometry_script: bool = True,
) -> tuple[types.ModuleType, dict[str, Any]]:
    """构造带严格关键字 Rotator 校验、事务记录、双重标签销毁与 GeometryScript 仿真的 unreal 桩。"""
    mod = types.ModuleType("unreal")
    state: dict[str, Any] = {
        "actors": list(initial_actors or []),
        "events": [],
        "spawn_count": 0,
        "destroy_count": 0,
        "transactions": [],
        "boolean_calls": [],
        "primitive_calls": [],
    }

    class _Vector:
        def __init__(self, x: float = 0.0, y: float = 0.0, z: float = 0.0) -> None:
            self.x = float(x)
            self.y = float(y)
            self.z = float(z)

    class _Rotator:
        def __init__(self, *, pitch: float = 0.0, yaw: float = 0.0, roll: float = 0.0) -> None:
            # 强制要求显式关键字传参，杜绝 UE Python 位置参数 (roll, pitch, yaw) 顺序踩坑
            self.pitch = float(pitch)
            self.yaw = float(yaw)
            self.roll = float(roll)

    class _Transform:
        def __init__(
            self,
            location: _Vector | None = None,
            rotation: _Rotator | None = None,
            scale: _Vector | None = None,
        ) -> None:
            self.location = location or _Vector()
            self.rotation = rotation or _Rotator()
            self.scale = scale or _Vector(1.0, 1.0, 1.0)

    class _Box:
        def __init__(self, min_v: _Vector, max_v: _Vector) -> None:
            self.min = min_v
            self.max = max_v

    class _ClassObj:
        def __init__(self, name: str) -> None:
            self._name = name

        def get_name(self) -> str:
            return self._name

    class _StaticMeshAsset:
        def __init__(self, path: str) -> None:
            self._path = path

        def get_path_name(self) -> str:
            return self._path

        def get_bounding_box(self) -> _Box:
            return _Box(_Vector(-50.0, -50.0, -50.0), _Vector(50.0, 50.0, 50.0))

    class _StaticMeshComponent:
        def __init__(self) -> None:
            self.static_mesh: _StaticMeshAsset | None = None
            self.materials: dict[int, Any] = {}

        def set_static_mesh(self, mesh: _StaticMeshAsset) -> None:
            self.static_mesh = mesh

        def set_material(self, index: int, mat: Any) -> None:
            self.materials[int(index)] = mat

    class _DynamicMesh:
        def __init__(self) -> None:
            self.min_x = 0.0
            self.max_x = 0.0
            self.min_y = 0.0
            self.max_y = 0.0
            self.min_z = 0.0
            self.max_z = 0.0
            self.has_geom = False
            self.triangles = 0

        def reset(self) -> None:
            self.min_x = self.max_x = 0.0
            self.min_y = self.max_y = 0.0
            self.min_z = self.max_z = 0.0
            self.has_geom = False
            self.triangles = 0

        def include_box(self, cx: float, cy: float, cz: float, dx: float, dy: float, dz: float) -> None:
            hx, hy, hz = abs(dx) * 0.5, abs(dy) * 0.5, abs(dz) * 0.5
            x0, x1 = cx - hx, cx + hx
            y0, y1 = cy - hy, cy + hy
            z0, z1 = cz - hz, cz + hz
            if not self.has_geom:
                self.min_x, self.max_x = x0, x1
                self.min_y, self.max_y = y0, y1
                self.min_z, self.max_z = z0, z1
                self.has_geom = True
            else:
                self.min_x = min(self.min_x, x0)
                self.max_x = max(self.max_x, x1)
                self.min_y = min(self.min_y, y0)
                self.max_y = max(self.max_y, y1)
                self.min_z = min(self.min_z, z0)
                self.max_z = max(self.max_z, z1)
            self.triangles += 12

        def get_triangle_count(self) -> int:
            return self.triangles

    class _DynamicMeshComponent:
        def __init__(self) -> None:
            self._mesh = _DynamicMesh()
            self.complex_collision_enabled = False
            self.materials: dict[int, Any] = {}

        def get_dynamic_mesh(self) -> _DynamicMesh:
            return self._mesh

        def set_material(self, index: int, mat: Any) -> None:
            self.materials[int(index)] = mat

        def enable_complex_as_simple_collision(self) -> None:
            self.complex_collision_enabled = True

    class _BaseActor:
        _cls_label = "Actor"

        def __init__(self, loc: _Vector, rot: _Rotator) -> None:
            self._loc = _Vector(loc.x, loc.y, loc.z)
            self._rot = _Rotator(pitch=rot.pitch, yaw=rot.yaw, roll=rot.roll)
            self._scale = _Vector(1.0, 1.0, 1.0)
            self._label = self._cls_label
            self.tags: list[str] = []
            self.modified = False

        def modify(self) -> None:
            self.modified = True

        def get_class(self) -> _ClassObj:
            return _ClassObj(self._cls_label)

        def set_actor_label(self, label: str) -> None:
            self._label = str(label)

        def get_actor_label(self) -> str:
            return self._label

        def get_path_name(self) -> str:
            return f"/Game/TestLevel.TestLevel:PersistentLevel.{self._label}"

        def get_actor_location(self) -> _Vector:
            return _Vector(self._loc.x, self._loc.y, self._loc.z)

        def set_actor_location(self, loc: _Vector, sweep: bool = False, teleport: bool = False) -> None:
            _ = (sweep, teleport)
            self._loc = _Vector(loc.x, loc.y, loc.z)

        def get_actor_rotation(self) -> _Rotator:
            return _Rotator(pitch=self._rot.pitch, yaw=self._rot.yaw, roll=self._rot.roll)

        def set_actor_rotation(self, rot: _Rotator, teleport_physics: bool = False) -> None:
            _ = teleport_physics
            self._rot = _Rotator(pitch=rot.pitch, yaw=rot.yaw, roll=rot.roll)

        def get_actor_scale3d(self) -> _Vector:
            return _Vector(self._scale.x, self._scale.y, self._scale.z)

        def set_actor_scale3d(self, scl: _Vector) -> None:
            self._scale = _Vector(scl.x, scl.y, scl.z)

    class StaticMeshActor(_BaseActor):
        _cls_label = "StaticMeshActor"

        def __init__(self, loc: _Vector, rot: _Rotator) -> None:
            super().__init__(loc, rot)
            self.static_mesh_component = _StaticMeshComponent()

    class DynamicMeshActor(_BaseActor):
        _cls_label = "DynamicMeshActor"

        def __init__(self, loc: _Vector, rot: _Rotator) -> None:
            super().__init__(loc, rot)
            self.dynamic_mesh_component = _DynamicMeshComponent()
            self.compute_meshes_released = False

        def allocate_compute_mesh(self) -> _DynamicMesh:
            return _DynamicMesh()

        def release_all_compute_meshes(self) -> None:
            self.compute_meshes_released = True

    class _EditorActorSubsystem:
        def get_all_level_actors(self) -> list[Any]:
            state["events"].append("get_all_level_actors")
            return list(state["actors"])

        def destroy_actor(self, actor: Any) -> bool:
            state["events"].append("destroy_actor")
            if actor in state["actors"]:
                state["actors"].remove(actor)
                state["destroy_count"] += 1
                return True
            return False

        def spawn_actor_from_class(self, cls: Any, location: _Vector, rotation: _Rotator) -> Any:
            state["events"].append("spawn_actor_from_class")
            assert state["transactions"] and state["transactions"][-1]["active"], (
                "spawn_actor_from_class 必须在活跃的 ScopedEditorTransaction 内调用"
            )
            inst = cls(location, rotation)
            state["actors"].append(inst)
            state["spawn_count"] += 1
            return inst

    class _ScopedEditorTransaction:
        def __init__(self, desc: str) -> None:
            self.record = {"desc": str(desc), "active": False, "closed": False}

        def __enter__(self) -> _ScopedEditorTransaction:
            self.record["active"] = True
            state["transactions"].append(self.record)
            state["events"].append("tx_enter")
            return self

        def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> bool:
            self.record["active"] = False
            self.record["closed"] = True
            state["events"].append("tx_exit")
            return False

    class _EditorAssetLibrary:
        @staticmethod
        def load_asset(path: str) -> Any:
            s = str(path)
            if "/Engine/BasicShapes/Cube" in s or "/Engine/BasicShapes/Cylinder" in s:
                return _StaticMeshAsset(s)
            return {"material_path": s}

    class _GeometryScriptPrimitiveOptions:
        pass

    class _GeometryScriptMeshBooleanOptions:
        def set_editor_property(self, name: str, val: Any) -> None:
            setattr(self, name, val)

    class _GeometryScriptPrimitiveOriginMode:
        CENTER = 0
        BASE = 1

    class _GeometryScriptBooleanOperation:
        UNION = 0
        INTERSECT = 1
        SUBTRACT = 2

    class _GeometryScriptSplitNormalsOptions:
        pass

    class _GeometryScriptCalculateNormalsOptions:
        pass

    class _GeometryScriptMeshSelection:
        pass

    class _GeometryScriptPrimitives:
        @staticmethod
        def append_box(
            target_mesh: _DynamicMesh,
            primitive_options: Any,
            transform: _Transform,
            dimension_x: float = 100.0,
            dimension_y: float = 100.0,
            dimension_z: float = 100.0,
            steps_x: int = 0,
            steps_y: int = 0,
            steps_z: int = 0,
            origin: int = _GeometryScriptPrimitiveOriginMode.BASE,
        ) -> _DynamicMesh:
            _ = (primitive_options, steps_x, steps_y, steps_z)
            state["primitive_calls"].append(
                {
                    "shape": "box",
                    "origin": origin,
                    "size": (float(dimension_x), float(dimension_y), float(dimension_z)),
                    "loc": (transform.location.x, transform.location.y, transform.location.z),
                }
            )
            z_off = float(dimension_z) * 0.5 if origin == _GeometryScriptPrimitiveOriginMode.BASE else 0.0
            target_mesh.include_box(
                transform.location.x,
                transform.location.y,
                transform.location.z + z_off,
                float(dimension_x),
                float(dimension_y),
                float(dimension_z),
            )
            return target_mesh

        @staticmethod
        def append_cylinder(
            target_mesh: _DynamicMesh,
            primitive_options: Any,
            transform: _Transform,
            radius: float = 50.0,
            height: float = 100.0,
            radial_steps: int = 12,
            height_steps: int = 0,
            capped: bool = True,
            origin: int = _GeometryScriptPrimitiveOriginMode.BASE,
        ) -> _DynamicMesh:
            _ = (primitive_options, radial_steps, height_steps, capped)
            state["primitive_calls"].append(
                {
                    "shape": "cylinder",
                    "origin": origin,
                    "radius": float(radius),
                    "height": float(height),
                    "loc": (transform.location.x, transform.location.y, transform.location.z),
                    "rot": (transform.rotation.pitch, transform.rotation.yaw, transform.rotation.roll),
                }
            )
            z_off = float(height) * 0.5 if origin == _GeometryScriptPrimitiveOriginMode.BASE else 0.0
            d = float(radius) * 2.0
            target_mesh.include_box(
                transform.location.x,
                transform.location.y,
                transform.location.z + z_off,
                d,
                d,
                float(height),
            )
            return target_mesh

    class _GeometryScriptMeshBooleans:
        @staticmethod
        def apply_mesh_boolean(
            target_mesh: _DynamicMesh,
            target_transform: _Transform,
            tool_mesh: _DynamicMesh,
            tool_transform: _Transform,
            operation: int,
            options: Any,
        ) -> _DynamicMesh:
            _ = (target_transform, tool_transform, options)
            state["boolean_calls"].append({"operation": operation, "tool_triangles": tool_mesh.triangles})
            if operation == _GeometryScriptBooleanOperation.UNION and tool_mesh.has_geom:
                cx = 0.5 * (tool_mesh.min_x + tool_mesh.max_x)
                cy = 0.5 * (tool_mesh.min_y + tool_mesh.max_y)
                cz = 0.5 * (tool_mesh.min_z + tool_mesh.max_z)
                target_mesh.include_box(
                    cx,
                    cy,
                    cz,
                    tool_mesh.max_x - tool_mesh.min_x,
                    tool_mesh.max_y - tool_mesh.min_y,
                    tool_mesh.max_z - tool_mesh.min_z,
                )
            else:
                # 内部开洞（SUBTRACT）不改变外包络盒，但增加布尔剖分三角面数
                target_mesh.triangles += max(4, tool_mesh.triangles)
            return target_mesh

    class _GeometryScriptNormals:
        @staticmethod
        def compute_split_normals(mesh: _DynamicMesh, split_opts: Any, calc_opts: Any) -> _DynamicMesh:
            _ = (split_opts, calc_opts)
            return mesh

    class _GeometryScriptUVs:
        @staticmethod
        def set_mesh_u_vs_from_box_projection(
            mesh: _DynamicMesh,
            uv_set_index: int,
            transform: _Transform,
            selection: Any,
            min_island_tris: int = 2,
        ) -> _DynamicMesh:
            _ = (uv_set_index, transform, selection, min_island_tris)
            return mesh

    class _GeometryScriptMeshQueries:
        @staticmethod
        def get_mesh_bounding_box(mesh: _DynamicMesh) -> _Box:
            return _Box(
                _Vector(mesh.min_x, mesh.min_y, mesh.min_z),
                _Vector(mesh.max_x, mesh.max_y, mesh.max_z),
            )

    actor_sub = _EditorActorSubsystem()
    mod.Vector = _Vector  # type: ignore[attr-defined]
    mod.Rotator = _Rotator  # type: ignore[attr-defined]
    mod.Transform = _Transform  # type: ignore[attr-defined]
    mod.StaticMeshActor = StaticMeshActor  # type: ignore[attr-defined]
    mod.EditorActorSubsystem = _EditorActorSubsystem  # type: ignore[attr-defined]
    mod.ScopedEditorTransaction = _ScopedEditorTransaction  # type: ignore[attr-defined]
    mod.EditorAssetLibrary = _EditorAssetLibrary  # type: ignore[attr-defined]
    mod.GeometryScript_MeshQueries = _GeometryScriptMeshQueries  # type: ignore[attr-defined]
    mod.get_editor_subsystem = lambda cls: actor_sub if cls is _EditorActorSubsystem else None  # type: ignore[attr-defined]

    if enable_geometry_script:
        mod.DynamicMeshActor = DynamicMeshActor  # type: ignore[attr-defined]
        mod.DynamicMesh = _DynamicMesh  # type: ignore[attr-defined]
        mod.GeometryScriptPrimitiveOptions = _GeometryScriptPrimitiveOptions  # type: ignore[attr-defined]
        mod.GeometryScriptMeshBooleanOptions = _GeometryScriptMeshBooleanOptions  # type: ignore[attr-defined]
        mod.GeometryScriptPrimitiveOriginMode = _GeometryScriptPrimitiveOriginMode  # type: ignore[attr-defined]
        mod.GeometryScriptBooleanOperation = _GeometryScriptBooleanOperation  # type: ignore[attr-defined]
        mod.GeometryScriptSplitNormalsOptions = _GeometryScriptSplitNormalsOptions  # type: ignore[attr-defined]
        mod.GeometryScriptCalculateNormalsOptions = _GeometryScriptCalculateNormalsOptions  # type: ignore[attr-defined]
        mod.GeometryScriptMeshSelection = _GeometryScriptMeshSelection  # type: ignore[attr-defined]
        mod.GeometryScript_Primitives = _GeometryScriptPrimitives  # type: ignore[attr-defined]
        mod.GeometryScript_MeshBooleans = _GeometryScriptMeshBooleans  # type: ignore[attr-defined]
        mod.GeometryScript_Normals = _GeometryScriptNormals  # type: ignore[attr-defined]
        mod.GeometryScript_UVs = _GeometryScriptUVs  # type: ignore[attr-defined]

    return mod, state


def _make_preexisting_stub_actor(label: str, tags: list[str]) -> Any:
    """构造用于验证双重标签幂等清理边界的预存关卡 Actor。"""

    class _PreActor:
        def __init__(self) -> None:
            self.tags = list(tags)
            self._label = label

        def get_actor_label(self) -> str:
            return self._label

    return _PreActor()


def test_script_cleans_previous_by_double_tag_first() -> None:
    """清理逻辑必须严格位于首个 spawn 之前，且仅销毁同时具备 UEH_Studio 与 UEH_Studio_{prefix} 的旧 Actor。"""
    spec = load_scene_spec(SCENES_DIR / "cyber_vault.scene.json")
    code = build_ue_graybox_script(spec, prefix="Vault")

    assert "destroy_actor" in code
    assert "spawn_actor_from_class" in code
    assert code.index("destroy_actor") < code.index("spawn_actor_from_class")
    assert '"UEH_Studio"' in code or "'UEH_Studio'" in code
    assert '"UEH_Studio_"' in code or "'UEH_Studio_'" in code

    stale_target = _make_preexisting_stub_actor("Old_Target", ["UEH_Studio", "UEH_Studio_Vault"])
    only_studio = _make_preexisting_stub_actor("Only_Studio", ["UEH_Studio"])
    only_subtag = _make_preexisting_stub_actor("Only_Subtag", ["UEH_Studio_Vault"])
    other_partition = _make_preexisting_stub_actor("Other_Partition", ["UEH_Studio", "UEH_Studio_Tingyu"])
    plain_level_actor = _make_preexisting_stub_actor("SunLight", [])

    fake_unreal, state = _make_fake_unreal_builder_env(
        [stale_target, only_studio, only_subtag, other_partition, plain_level_actor]
    )
    prebound_result: dict[str, Any] = {}
    ns: dict[str, Any] = {"unreal": fake_unreal, "RESULT": prebound_result}
    exec(compile(code, "<test_double_tag_cleanup>", "exec"), ns, ns)

    assert prebound_result["removed_count"] == 1
    assert prebound_result["created_count"] == len(spec.elements) == 19
    assert prebound_result["prefix"] == "Vault"

    events = state["events"]
    first_destroy_idx = events.index("destroy_actor")
    first_spawn_idx = events.index("spawn_actor_from_class")
    assert events[0] == "tx_enter"
    assert first_destroy_idx < first_spawn_idx
    assert events[-1] == "tx_exit"

    remaining = state["actors"]
    assert stale_target not in remaining
    assert only_studio in remaining
    assert only_subtag in remaining
    assert other_partition in remaining
    assert plain_level_actor in remaining


def test_one_actor_per_element() -> None:
    """每个 SceneSpec 元素必须严格生成恰好 1 个 Actor（cyber_vault 为 19，tingyu_courtyard 为 18）。"""
    cases = [
        ("cyber_vault.scene.json", "Vault", 19),
        ("tingyu_courtyard.scene.json", "Tingyu", 18),
    ]
    for filename, prefix, expected_count in cases:
        spec = load_scene_spec(SCENES_DIR / filename)
        assert len(spec.elements) == expected_count
        code = build_ue_graybox_script(spec, prefix=prefix)
        payload = _extract_b64_payload(code)
        assert len(payload["elements"]) == expected_count

        fake_unreal, state = _make_fake_unreal_builder_env()
        ns: dict[str, Any] = {"unreal": fake_unreal}
        exec(compile(code, f"<test_count_{prefix}>", "exec"), ns, ns)

        assert state["spawn_count"] == expected_count
        assert len(state["actors"]) == expected_count
        assert ns["RESULT"] == {
            "created_count": expected_count,
            "removed_count": 0,
            "prefix": prefix,
        }


def test_lock_role_id_tags_present() -> None:
    """每个生成的 Actor 须齐全携带 5 个标准标签与 UEH_{prefix}_{id} 标签名，且与 ue_io 零误差往返闭合。"""
    cases = [
        ("cyber_vault.scene.json", "Vault", (0.0, 0.0, 0.0)),
        ("tingyu_courtyard.scene.json", "Tingyu", (0.0, 8000.0, 0.0)),
    ]
    for filename, prefix, origin_cm in cases:
        spec = load_scene_spec(SCENES_DIR / filename)
        code = build_ue_graybox_script(spec, prefix=prefix, origin_cm=origin_cm)
        fake_unreal, state = _make_fake_unreal_builder_env()
        ns: dict[str, Any] = {"unreal": fake_unreal}
        exec(compile(code, f"<test_tags_{prefix}>", "exec"), ns, ns)

        actor_by_label = {a.get_actor_label(): a for a in state["actors"]}
        assert len(actor_by_label) == len(spec.elements)

        for elem in spec.elements:
            expected_label = f"UEH_{prefix}_{elem.id}"
            assert expected_label in actor_by_label
            actor = actor_by_label[expected_label]
            expected_tags = [
                "UEH_Studio",
                f"UEH_Studio_{prefix}",
                f"UEH_Lock_{elem.lock}",
                f"UEH_Role_{elem.role}",
                f"UEH_Id_{elem.id}",
            ]
            assert actor.tags == expected_tags

        # 闭环验证：直接用 ue_io.build_ue_actor_dump_script 导出并通过 observed_from_ue_dump 核验零偏差
        dump_code = build_ue_actor_dump_script(prefix)
        dump_ns: dict[str, Any] = {"unreal": fake_unreal, "RESULT": {}}
        exec(compile(dump_code, f"<test_dump_{prefix}>", "exec"), dump_ns, dump_ns)
        observed = observed_from_ue_dump(dump_ns["RESULT"], origin_cm=origin_cm)
        assert len(observed) == len(spec.elements)

        fidelity = compute_layout_fidelity(spec, observed)
        assert fidelity["position_rmse_m"] == 0.0
        assert fidelity["xz_rmse_m"] == 0.0
        assert fidelity["mean_footprint_iou"] == 1.0
        assert fidelity["matched_count"] == fidelity["gt_total"] == len(spec.landmark_ids)

        audit = compute_lock_audit(spec, observed)
        assert audit["locked_mutated"] == 0
        assert audit["locked_deleted"] == 0
        assert audit["protected_preserved"] == audit["protected_total"]


def test_passes_ue_ast_rules_and_has_no_disk_save() -> None:
    """两个场景及布尔/圆柱场景生成的脚本均须零禁用 API、零磁盘落盘，并通过 UE SchemaValidator AST 预检。"""
    from ue_harness.gateway.schema_validator import SchemaValidator
    from ue_harness.models import ToolCallRequest

    validator = SchemaValidator()
    specs = [
        ("Vault", load_scene_spec(SCENES_DIR / "cyber_vault.scene.json")),
        ("Tingyu", load_scene_spec(SCENES_DIR / "tingyu_courtyard.scene.json")),
    ]
    for prefix, spec in specs:
        code = build_ue_graybox_script(spec, prefix=prefix, origin_cm=(0.0, 8000.0, 0.0))
        assert "EditorLevelLibrary" not in code
        assert "EditorActorSubsystem" in code
        assert "ScopedEditorTransaction" in code
        for banned_save in (
            "save_asset",
            "save_assets",
            "save_current_level",
            "save_all_dirty_levels",
            ".uasset",
            ".umap",
        ):
            assert banned_save not in code

        validator.validate(
            ToolCallRequest(
                call_id=f"test_ue_builder_ast_{prefix}",
                tool_name="execute_python",
                toolset="python_exec",
                arguments={"code": code},
            )
        )

    # 校验 modality.__init__ PEP 562 延迟导出与模块导入边界
    assert "build_ue_graybox_script" in modality_pkg.__all__
    assert modality_pkg.build_ue_graybox_script is build_ue_graybox_script

    ue_builder_py = PKG_ROOT / "src" / "gah_evals" / "modality" / "ue_builder.py"
    tree = ast.parse(ue_builder_py.read_text(encoding="utf-8"), filename=str(ue_builder_py))
    forbidden_pkgs = {"legacy_judges", "godot_harness", "ue_agent_harness"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name.split(".")[0] not in forbidden_pkgs
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert node.module.split(".")[0] not in forbidden_pkgs


def test_parameters_are_base64_injected() -> None:
    """所有动态参数（prefix 与两个场景的全部元素 id 原文）均须通过 Base64 JSON 注入，不得裸现于脚本源码。"""
    cases = [
        ("cyber_vault.scene.json", "VaultPartitionAlpha"),
        ("tingyu_courtyard.scene.json", "TingyuPartitionBeta"),
    ]
    for filename, prefix in cases:
        spec = load_scene_spec(SCENES_DIR / filename)
        code = build_ue_graybox_script(spec, prefix=prefix, origin_cm=(120.0, 8000.0, -40.0))
        assert "base64.b64decode" in code
        assert prefix not in code
        for elem in spec.elements:
            assert elem.id not in code, f"元素 id {elem.id!r} 不得直接出现在生成脚本源码中"


def test_cylinder_and_geometry_script_boolean_roundtrip() -> None:
    """验证圆柱资产分支与 GeometryScript 动态网格布尔减法（月洞门 + 方花窗 + CENTER 原点 + 复杂碰撞）零偏差闭合。"""
    spec = SceneSpec(
        scene_id="custom_bool_and_cyl",
        title="圆柱与月洞门布尔开洞专项测试",
        elements=[
            ElementSpec(
                id="col_round_a",
                role="pillar",
                kind="pillar",
                lock="locked",
                position_m=(-2.5, 1.5, -3.0),
                extent_m=(0.6, 3.0, 0.6),
                yaw_deg=30.0,
            ),
            ElementSpec(
                id="col_round_b",
                role="pillar",
                kind="box",
                lock="protected",
                position_m=(2.5, 1.5, -3.0),
                extent_m=(0.5, 3.0, 0.5),
                yaw_deg=-45.0,
                params={"shape": "cylinder"},
            ),
            ElementSpec(
                id="moon_gate_wall_elem",
                role="wall",
                kind="box",
                lock="locked",
                position_m=(7.55, 1.72, -1.8),
                extent_m=(6.9, 3.44, 0.36),
                yaw_deg=0.0,
                params={
                    "boolean": [
                        {
                            "id": "moon_opening",
                            "op": "subtract",
                            "shape": "cylinder",
                            "axis": "z",
                            "center_m": [7.45, 1.48, -1.8],
                            "radius_m": 1.24,
                            "depth_m": 0.44,
                        },
                        {
                            "id": "leak_window",
                            "op": "subtract",
                            "shape": "box",
                            "center_m": [5.15, 1.95, -1.8],
                            "extent_m": [1.12, 1.12, 0.44],
                        },
                    ]
                },
            ),
        ],
        landmark_ids=["col_round_a", "col_round_b", "moon_gate_wall_elem"],
        ray_checks=[],
        zones=[],
    )

    code = build_ue_graybox_script(spec, prefix="BoolTest", origin_cm=(0.0, 5000.0, 0.0))
    for elem in spec.elements:
        assert elem.id not in code

    fake_unreal, state = _make_fake_unreal_builder_env(enable_geometry_script=True)
    ns: dict[str, Any] = {"unreal": fake_unreal}
    exec(compile(code, "<test_cyl_and_bool>", "exec"), ns, ns)

    assert state["spawn_count"] == 3
    by_label = {a.get_actor_label(): a for a in state["actors"]}

    col_a = by_label["UEH_BoolTest_col_round_a"]
    col_b = by_label["UEH_BoolTest_col_round_b"]
    assert col_a.get_class().get_name() == "StaticMeshActor"
    assert col_b.get_class().get_name() == "StaticMeshActor"
    assert col_a.static_mesh_component.static_mesh.get_path_name() == "/Engine/BasicShapes/Cylinder"
    assert col_b.static_mesh_component.static_mesh.get_path_name() == "/Engine/BasicShapes/Cylinder"

    moon_wall = by_label["UEH_BoolTest_moon_gate_wall_elem"]
    assert moon_wall.get_class().get_name() == "DynamicMeshActor"
    assert moon_wall.dynamic_mesh_component.complex_collision_enabled is True
    assert moon_wall.compute_meshes_released is True
    assert len(state["boolean_calls"]) == 2
    assert all(
        c["operation"] == fake_unreal.GeometryScriptBooleanOperation.SUBTRACT
        for c in state["boolean_calls"]
    )
    # 所有 GeometryScript 图元均须显式采用 CENTER 原点模式以保证中心点与包围盒零偏移
    assert all(
        p["origin"] == fake_unreal.GeometryScriptPrimitiveOriginMode.CENTER
        for p in state["primitive_calls"]
    )

    dump_code = build_ue_actor_dump_script("BoolTest")
    dump_ns: dict[str, Any] = {"unreal": fake_unreal, "RESULT": {}}
    exec(compile(dump_code, "<test_bool_dump>", "exec"), dump_ns, dump_ns)
    observed = observed_from_ue_dump(dump_ns["RESULT"], origin_cm=(0.0, 5000.0, 0.0))

    fidelity = compute_layout_fidelity(spec, observed)
    assert fidelity["position_rmse_m"] == 0.0
    assert fidelity["mean_footprint_iou"] == 1.0
    audit = compute_lock_audit(spec, observed)
    assert audit["locked_mutated"] == 0
    assert audit["locked_deleted"] == 0


def test_cli_build_ue_outputs_script_without_live(capsys: pytest.CaptureFixture[str]) -> None:
    """CLI build-ue 不加 --live 时须仅向 stdout 输出生成的脚本且退出码为 0。"""
    scene_path = SCENES_DIR / "cyber_vault.scene.json"
    rc = modality_cli_main(
        [
            "build-ue",
            "--scene",
            str(scene_path),
            "--prefix",
            "VaultCli",
            "--origin-cm",
            "0",
            "8000",
            "0",
        ]
    )
    assert rc == 0
    captured = capsys.readouterr()
    assert captured.err == ""

    expected = build_ue_graybox_script(
        load_scene_spec(scene_path),
        prefix="VaultCli",
        origin_cm=(0.0, 8000.0, 0.0),
    )
    assert captured.out == expected
    ast.parse(captured.out)

    # 同时验证独立子进程 python -m gah_evals.modality build-ue 调用
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(
        [
            str(PKG_ROOT / "src"),
            str(PKG_ROOT.parent / "gah_ir" / "src"),
            str(PKG_ROOT.parent / "gah_core" / "src"),
        ]
    )
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "gah_evals.modality",
            "build-ue",
            "--scene",
            str(scene_path),
            "--prefix",
            "VaultCli",
        ],
        cwd=str(PKG_ROOT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stderr == ""
    assert proc.stdout == build_ue_graybox_script(load_scene_spec(scene_path), prefix="VaultCli")


def test_live_runner_idempotent_double_execution_on_bridge_stub() -> None:
    """验证 run_ue_graybox_live 连续两次执行满足幂等替换（removed_count == created_count）及指标零偏差。"""
    fake_unreal, _state = _make_fake_unreal_builder_env()

    class _FakeHealth:
        healthy = True
        error = None

    class _FakeAdapterResult:
        def __init__(self, data: dict[str, Any]) -> None:
            self.success = True
            self.data = {"ok": True, "success": True, "result": data}
            self.error = None

    class _FakeBridge:
        def connect(self) -> _FakeHealth:
            return _FakeHealth()

        def execute_serial(
            self, action: str, params: dict[str, Any] | None, timeout_s: float = 30.0
        ) -> _FakeAdapterResult:
            _ = timeout_s
            assert action == "execute_python"
            assert params is not None
            ns: dict[str, Any] = {"unreal": fake_unreal, "RESULT": {}}
            exec(compile(params["code"], "<fake_bridge_exec>", "exec"), ns, ns)
            return _FakeAdapterResult(dict(ns["RESULT"]))

    bridge = _FakeBridge()
    vault_spec = load_scene_spec(SCENES_DIR / "cyber_vault.scene.json")
    tingyu_spec = load_scene_spec(SCENES_DIR / "tingyu_courtyard.scene.json")

    first_vault = run_ue_graybox_live(vault_spec, prefix="Vault", origin_cm=(0.0, 0.0, 0.0), adapter=bridge)
    second_vault = run_ue_graybox_live(vault_spec, prefix="Vault", origin_cm=(0.0, 0.0, 0.0), adapter=bridge)
    assert first_vault["created_count"] == 19
    assert first_vault["removed_count"] == 0
    assert second_vault["created_count"] == 19
    assert second_vault["removed_count"] == 19
    assert second_vault["layout_fidelity"]["position_rmse_m"] <= 0.01
    assert second_vault["layout_fidelity"]["mean_footprint_iou"] >= 0.99
    assert second_vault["lock_audit"]["locked_mutated"] == 0
    assert second_vault["lock_audit"]["locked_deleted"] == 0

    first_tingyu = run_ue_graybox_live(
        tingyu_spec, prefix="Tingyu", origin_cm=(0.0, 8000.0, 0.0), adapter=bridge
    )
    second_tingyu = run_ue_graybox_live(
        tingyu_spec, prefix="Tingyu", origin_cm=(0.0, 8000.0, 0.0), adapter=bridge
    )
    assert first_tingyu["created_count"] == 18
    assert first_tingyu["removed_count"] == 0
    assert second_tingyu["created_count"] == 18
    assert second_tingyu["removed_count"] == 18
    assert second_tingyu["layout_fidelity"]["position_rmse_m"] <= 0.01
    assert second_tingyu["layout_fidelity"]["mean_footprint_iou"] >= 0.99
    assert second_tingyu["lock_audit"]["locked_mutated"] == 0
    assert second_tingyu["lock_audit"]["locked_deleted"] == 0

