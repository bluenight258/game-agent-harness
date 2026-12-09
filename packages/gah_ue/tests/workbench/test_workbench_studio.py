"""创作工坊（studio.py）核心目录、几何引擎、配方编译器与原子存储单元测试。"""

from __future__ import annotations

import ast
import base64
import json
import math
from pathlib import Path
import re
import struct
from typing import Any
import zlib

import pytest

from ue_harness.gateway.schema_validator import SchemaValidator
from ue_harness.models import ToolCallRequest
from ue_harness.workbench.studio import (
    BLOCK_CATEGORIES,
    BUILTIN_PROMPT_BLOCKS,
    RECIPE_DEFINITIONS,
    SAMPLE_SKETCHES,
    STUDIO_LIMITS,
    StudioStore,
    StudioValidationError,
    compile_studio_bundle,
    normalize_sketch_document,
    slice_wall_with_doors,
    summarize_sketch,
)

SAFE_ASCII_CHARS = frozenset({"·", "#", "D", "W", "O", "=", "*", "S", "T", "^", "X", "@", ":", "+", "\n"})
_CFG_B64_RE = re.compile(r'base64\.b64decode\("([A-Za-z0-9+/=]+)"\)')


def _make_png_bytes(width: int = 1, height: int = 1, *, payload_pad: int = 0) -> bytes:
    """构造带合法签名、IHDR 与可选 IDAT 填充的 PNG 字节流。"""
    sig = b"\x89PNG\r\n\x1a\n"

    def _chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)

    ihdr_data = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    raw_scanline = b"\x00" + b"\xff\x00\xff\xff"
    idat_data = zlib.compress(raw_scanline)
    chunks = [_chunk(b"IHDR", ihdr_data), _chunk(b"IDAT", idat_data)]
    if payload_pad > 0:
        chunks.append(_chunk(b"tEXt", b"pad=" + (b"A" * payload_pad)))
    chunks.append(_chunk(b"IEND", b""))
    return sig + b"".join(chunks)


def _extract_embedded_cfg(python_code: str) -> dict[str, Any]:
    match = _CFG_B64_RE.search(python_code)
    assert match is not None, "生成的 Python 脚本必须通过 base64.b64decode 注入 _CFG"
    decoded = base64.b64decode(match.group(1)).decode("utf-8")
    return dict(json.loads(decoded))


def test_builtin_catalog_counts_and_samples_valid() -> None:
    assert len(BLOCK_CATEGORIES) == 5
    cat_ids = {c["id"] for c in BLOCK_CATEGORIES}
    assert cat_ids == {"guardrail", "ue_spec", "style", "anim_gameplay", "verify"}

    assert len(BUILTIN_PROMPT_BLOCKS) == 12
    block_by_id = {b["id"]: b for b in BUILTIN_PROMPT_BLOCKS}
    assert set(block_by_id.keys()) == {
        "guard_tool_search",
        "guard_pie_safe",
        "guard_source_lock",
        "ue_modern_subsystems",
        "ue_coords_zup",
        "ue_idempotent_tx",
        "ue_batch_python",
        "style_obsidian_neon",
        "style_cinematic_pbr",
        "anim_highlevel_spec",
        "verify_readback",
        "verify_screenshot",
    }
    expected_enabled = {
        "guard_tool_search": True,
        "guard_pie_safe": True,
        "guard_source_lock": False,
        "ue_modern_subsystems": True,
        "ue_coords_zup": True,
        "ue_idempotent_tx": True,
        "ue_batch_python": True,
        "style_obsidian_neon": False,
        "style_cinematic_pbr": False,
        "anim_highlevel_spec": False,
        "verify_readback": True,
        "verify_screenshot": True,
    }
    for bid, block in block_by_id.items():
        assert block["builtin"] is True
        assert block["category"] in cat_ids
        assert block["default_enabled"] is expected_enabled[bid]
        for required_key in ("id", "category", "title", "summary", "template", "tags", "variables"):
            assert required_key in block
        assert "~" not in block["template"]

    assert "{prefix}" in block_by_id["ue_idempotent_tx"]["template"]
    assert "{emissive_power}" in block_by_id["style_obsidian_neon"]["template"]
    assert "{bloom_intensity}" in block_by_id["style_obsidian_neon"]["template"]
    for var in ("key_light_cd", "color_temp_k", "ev100_min", "ev100_max"):
        assert f"{{{var}}}" in block_by_id["style_cinematic_pbr"]["template"]

    assert STUDIO_LIMITS == {
        "max_actors": 200,
        "max_png_bytes": 4 * 1024 * 1024,
        "max_png_dim": 8192,
        "max_sketches": 60,
        "max_presets": 100,
        "max_preset_bytes": 512 * 1024,
        "max_custom_blocks": 60,
        "max_block_chars": 4096,
        "max_chat_sketches": 2,
        "max_primitives": 160,
        "max_strokes": 60,
        "max_stroke_summary_pts": 24,
        "max_zones": 24,
        "max_labels": 32,
        "max_floors": 8,
    }

    assert len(RECIPE_DEFINITIONS) == 9
    recipe_ids = [r["id"] for r in RECIPE_DEFINITIONS]
    assert recipe_ids == [
        "sketch_blockout",
        "parametric_room",
        "prop_array",
        "lighting_rig",
        "neon_material_pack",
        "geometry_sculpt_pack",
        "atmosphere_postprocess_rig",
        "camera_sequencer_rig",
        "collision_lod_audit",
    ]
    for recipe in RECIPE_DEFINITIONS:
        assert "defaults" in recipe and isinstance(recipe["defaults"], dict)
        assert "sliders" in recipe and isinstance(recipe["sliders"], list)
        for slider in recipe["sliders"]:
            for skey in ("key", "label", "type", "unit", "min", "max", "step", "default", "options", "group"):
                assert skey in slider

    assert len(SAMPLE_SKETCHES) == 5
    sample_ids = [s["id"] for s in SAMPLE_SKETCHES]
    assert sample_ids == [
        "neon_shooting_bay",
        "tactical_l_corridor",
        "cyber_arch_elevation",
        "duplex_neon_tower",
        "triplex_atrium_citadel",
    ]
    assert SAMPLE_SKETCHES[0]["mode"] == "topdown_xy"
    assert SAMPLE_SKETCHES[1]["mode"] == "topdown_xy"
    assert SAMPLE_SKETCHES[2]["mode"] == "elevation_xz"
    assert SAMPLE_SKETCHES[3]["mode"] == "topdown_xy"
    assert len(SAMPLE_SKETCHES[3]["floors"]) == 2
    assert SAMPLE_SKETCHES[4]["mode"] == "topdown_xy"
    assert len(SAMPLE_SKETCHES[4]["floors"]) == 3

    for sample in SAMPLE_SKETCHES:
        norm, warnings = normalize_sketch_document(sample)
        assert warnings == []
        summary = summarize_sketch(norm)
        assert summary["mode"] == sample["mode"]
        bundle = compile_studio_bundle({"recipe_id": "sketch_blockout", "sketch": sample})
        assert bundle["ast_check"]["passed"] is True
        assert bundle["estimated_actor_count"] > 0


def test_all_five_recipes_compile_valid_python_and_pass_ast_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    validator = SchemaValidator(strict_registry=False)
    sample_topdown = SAMPLE_SKETCHES[0]

    for recipe in RECIPE_DEFINITIONS:
        rid = recipe["id"]
        payload: dict[str, Any] = {"recipe_id": rid, "params": {}}
        if recipe["supports_sketch"]:
            payload["sketch"] = sample_topdown

        bundle = compile_studio_bundle(payload)
        code = bundle["python_code"]
        assert isinstance(code, str) and len(code) > 50
        assert "EditorLevelLibrary" not in code
        assert "delete_asset(" not in code
        if rid != "collision_lod_audit":
            assert "ScopedEditorTransaction" in code
        assert "RESULT" in code
        assert "unreal.log" in code
        assert "~" not in bundle["prompt"]

        ast.parse(code)
        validator.validate(
            ToolCallRequest(
                call_id=f"test_{rid}",
                tool_name="execute_python",
                toolset="python_exec",
                arguments={"code": code},
            )
        )
        assert bundle["ast_check"]["passed"] is True
        assert bundle["estimated_tokens"] > 0

        if rid == "lighting_rig":
            assert "LightUnits.CANDELAS" in code
            assert "PostProcessVolume" in code
        if rid == "neon_material_pack":
            assert bundle["save_after_write"] is False
            assert "UEH_Studio_Managed" in code
            assert "UEH_Studio_Prefix" in code
            assert "PROTECTED_ASSET_EXISTS" in code
            assert "get_game_world()" in code
            assert "EditorAssetLibrary" in code
            assert "MaterialEditingLibrary" in code
            assert "save_assets" in code

            save_bundle = compile_studio_bundle(
                {"recipe_id": rid, "params": {"save_assets": True, "instance_count": 6}}
            )
            assert save_bundle["save_after_write"] is True
            ast.parse(save_bundle["python_code"])

            with pytest.raises(StudioValidationError):
                compile_studio_bundle({"recipe_id": rid, "params": {"target_dir": "/Engine/Forbidden"}})
            with pytest.raises(StudioValidationError):
                compile_studio_bundle({"recipe_id": rid, "params": {"target_dir": "/Game/../Escape"}})
            with pytest.raises(StudioValidationError):
                compile_studio_bundle({"recipe_id": rid, "params": {"instance_count": 9}})
            with pytest.raises(StudioValidationError):
                compile_studio_bundle({"recipe_id": rid, "params": {"instance_count": 1}})

    # 通过模拟 unreal 子系统实测执行生成的 Python 脚本逻辑
    import sys
    import types

    class _FakeVec:
        def __init__(self, x: float = 0.0, y: float = 0.0, z: float = 0.0) -> None:
            self.x, self.y, self.z = x, y, z

    class _FakeRot:
        def __init__(self, pitch: float = 0.0, yaw: float = 0.0, roll: float = 0.0) -> None:
            self.pitch, self.yaw, self.roll = pitch, yaw, roll

    class _FakeColor:
        def __init__(self, r: float = 1.0, g: float = 1.0, b: float = 1.0, a: float = 1.0) -> None:
            self.r, self.g, self.b, self.a = r, g, b, a

    class _FakeComp:
        def __init__(self) -> None:
            self.props: dict[str, Any] = {}
            self.mesh: Any = None
            self.intensity_units: Any = None
            self.intensity: float = 0.0

        def modify(self) -> None:
            pass

        def set_static_mesh(self, mesh: Any) -> None:
            self.mesh = mesh

        def set_intensity_units(self, unit: Any) -> None:
            self.intensity_units = unit

        def set_intensity(self, val: float) -> None:
            self.intensity = val

        def set_light_color(self, col: Any) -> None:
            self.props["light_color"] = col

        def set_editor_property(self, k: str, v: Any) -> None:
            self.props[k] = v

    class _FakeActor:
        def __init__(
            self,
            label: str = "Actor",
            tags: list[str] | None = None,
            *,
            actor_class: Any = None,
            location: Any = None,
            rotation: Any = None,
        ) -> None:
            self._label = label
            self.tags: list[str] = list(tags or [])
            self.actor_class = actor_class
            self.location = location
            self.rotation = rotation
            self.static_mesh_component = _FakeComp()
            self._comp = _FakeComp()
            self._props: dict[str, Any] = {"settings": _FakeComp()}

        def modify(self) -> None:
            pass

        def set_actor_scale3d(self, _scale: Any) -> None:
            pass

        def set_actor_label(self, label: str) -> None:
            self._label = label

        def get_actor_label(self) -> str:
            return self._label

        def get_path_name(self) -> str:
            return f"/Game/Temp.{self._label}"

        def get_component_by_class(self, _cls: Any) -> _FakeComp:
            return self._comp

        def set_editor_property(self, k: str, v: Any) -> None:
            self._props[k] = v

        def get_editor_property(self, k: str) -> Any:
            return self._props.get(k)

    class _FakeAsset:
        def __init__(self, path: str) -> None:
            self.path = path
            self.metadata: dict[str, str] = {}

        def set_editor_property(self, _k: str, _v: Any) -> None:
            pass

    assets_db: dict[str, _FakeAsset] = {}
    level_actors: list[_FakeActor] = [
        _FakeActor("KeepSceneFloor", ["LevelBase"]),
        _FakeActor("KeepOtherStudio", ["UEH_Studio", "UEH_Studio_Other", "UEH_Recipe_prop_array"]),
        _FakeActor("OldRoomActor", ["UEH_Studio", "UEH_Studio_Room", "UEH_Recipe_parametric_room"]),
    ]
    game_world_state: dict[str, Any] = {"world": None}

    mat_ops: dict[str, list[Any]] = {"deleted_expr": [], "inst_parents": [], "inst_scalar_updates": []}

    class _EditorActorSubsystem:
        def get_all_level_actors(self) -> list[_FakeActor]:
            return list(level_actors)

        def destroy_actor(self, actor: _FakeActor) -> bool:
            if actor in level_actors:
                level_actors.remove(actor)
                return True
            return False

        def spawn_actor_from_class(self, cls: Any, loc: Any, rot: Any) -> _FakeActor:
            a = _FakeActor(actor_class=cls, location=loc, rotation=rot)
            level_actors.append(a)
            return a

    class _UnrealEditorSubsystem:
        def get_game_world(self) -> Any:
            return game_world_state["world"]

    class _ScopedTx:
        def __init__(self, _label: str) -> None:
            pass

        def __enter__(self) -> "_ScopedTx":
            return self

        def __exit__(self, *_args: Any) -> bool:
            return False

    class _EditorAssetLibrary:
        @staticmethod
        def load_asset(path: str) -> Any:
            return assets_db.get(path, _FakeAsset(path))

        @staticmethod
        def does_asset_exist(path: str) -> bool:
            return path in assets_db

        @staticmethod
        def set_metadata_tag(asset: _FakeAsset, key: str, val: str) -> None:
            asset.metadata[key] = val

        @staticmethod
        def get_metadata_tag(asset: _FakeAsset, key: str) -> str:
            return asset.metadata.get(key, "")

        @staticmethod
        def save_asset(path: str, only_if_is_dirty: bool = False) -> bool:
            return path in assets_db

    class _MatEditLib:
        @staticmethod
        def delete_all_material_expressions(asset: Any) -> None:
            mat_ops["deleted_expr"].append(asset.path)

        @staticmethod
        def create_material_expression(_asset: Any, _cls: Any, _x: int, _y: int) -> _FakeAsset:
            return _FakeAsset("expr")

        @staticmethod
        def connect_material_property(*_args: Any) -> None:
            pass

        @staticmethod
        def connect_material_expressions(*_args: Any) -> None:
            pass

        @staticmethod
        def recompile_material(_asset: Any) -> None:
            pass

        @staticmethod
        def set_material_instance_parent(inst: Any, parent: Any) -> None:
            mat_ops["inst_parents"].append((inst.path, parent.path))

        @staticmethod
        def set_material_instance_vector_parameter_value(*_args: Any) -> None:
            pass

        @staticmethod
        def set_material_instance_scalar_parameter_value(inst: Any, name: str, val: float) -> None:
            mat_ops["inst_scalar_updates"].append((inst.path, name, val))

        @staticmethod
        def update_material_instance(*_args: Any) -> None:
            pass

    class _AssetTools:
        def create_asset(self, name: str, folder: str, _cls: Any, _factory: Any) -> _FakeAsset:
            path = f"{folder}/{name}"
            a = _FakeAsset(path)
            assets_db[path] = a
            return a

    class _PointLightCls:
        pass

    class _PlayerStartCls:
        pass

    class _PostProcessVolumeCls:
        pass

    class _StaticMeshActorCls:
        pass

    fake_unreal = types.SimpleNamespace(
        EditorActorSubsystem=_EditorActorSubsystem,
        UnrealEditorSubsystem=_UnrealEditorSubsystem,
        ScopedEditorTransaction=_ScopedTx,
        EditorAssetLibrary=_EditorAssetLibrary,
        MaterialEditingLibrary=_MatEditLib,
        AssetToolsHelpers=types.SimpleNamespace(get_asset_tools=lambda: _AssetTools()),
        StaticMeshActor=_StaticMeshActorCls,
        PointLight=_PointLightCls,
        PointLightComponent=object,
        PlayerStart=_PlayerStartCls,
        PostProcessVolume=_PostProcessVolumeCls,
        LightUnits=types.SimpleNamespace(CANDELAS="CANDELAS"),
        Vector=_FakeVec,
        Rotator=_FakeRot,
        LinearColor=_FakeColor,
        Material=object,
        MaterialFactoryNew=lambda: object(),
        MaterialInstanceConstant=object,
        MaterialInstanceConstantFactoryNew=lambda: object(),
        MaterialExpressionVectorParameter=object,
        MaterialExpressionScalarParameter=object,
        MaterialExpressionMultiply=object,
        MaterialProperty=types.SimpleNamespace(
            MP_BASE_COLOR="BC", MP_METALLIC="MET", MP_ROUGHNESS="RGH", MP_EMISSIVE_COLOR="EM"
        ),
        log=lambda _msg: None,
        get_editor_subsystem=lambda cls: cls(),
    )
    monkeypatch.setitem(sys.modules, "unreal", fake_unreal)

    # 1) parametric_room 清理双重标签锁不误删其他前缀和原有场景 Actor
    room_code = compile_studio_bundle({"recipe_id": "parametric_room"})["python_code"]
    room_ns: dict[str, Any] = {"RESULT": {}}
    exec(compile(room_code, "<room_test>", "exec"), room_ns, room_ns)
    assert room_ns["RESULT"]["removed_count"] == 1
    assert any(a.get_actor_label() == "KeepSceneFloor" for a in level_actors)
    assert any(a.get_actor_label() == "KeepOtherStudio" for a in level_actors)

    # 2) neon_material_pack 首次新建 + 同前缀更新 + 非工坊保护跳过 + 全受保护报错 + PIE 兜底
    mat_code = compile_studio_bundle({"recipe_id": "neon_material_pack"})["python_code"]
    mat_ns1: dict[str, Any] = {"RESULT": {}}
    exec(compile(mat_code, "<mat_create>", "exec"), mat_ns1, mat_ns1)
    assert mat_ns1["RESULT"]["created_count"] == 5
    assert assets_db["/Game/UEH_Studio/Materials/M_StudioNeon"].metadata["UEH_Studio_Managed"] == "true"

    mat_ns2: dict[str, Any] = {"RESULT": {}}
    exec(compile(mat_code, "<mat_update>", "exec"), mat_ns2, mat_ns2)
    assert mat_ns2["RESULT"]["updated_count"] == 5

    # 2b) neon_material_pack clean_previous=False 保留既有节点与参数，并可补建缺失实例
    mat_keep_code = compile_studio_bundle(
        {"recipe_id": "neon_material_pack", "params": {"clean_previous": False}}
    )["python_code"]
    mat_ops["deleted_expr"].clear()
    mat_ops["inst_parents"].clear()
    mat_ops["inst_scalar_updates"].clear()
    mat_ns_keep_all: dict[str, Any] = {"RESULT": {}}
    exec(compile(mat_keep_code, "<mat_keep_all>", "exec"), mat_ns_keep_all, mat_ns_keep_all)
    assert mat_ns_keep_all["RESULT"]["created_count"] == 0
    assert mat_ns_keep_all["RESULT"]["updated_count"] == 0
    assert len(mat_ns_keep_all["RESULT"]["skipped_existing_assets"]) == 5
    assert mat_ops["deleted_expr"] == []
    assert mat_ops["inst_scalar_updates"] == []

    del assets_db["/Game/UEH_Studio/Materials/MI_NeonMat_02"]
    mat_ns_keep_missing: dict[str, Any] = {"RESULT": {}}
    exec(compile(mat_keep_code, "<mat_keep_missing>", "exec"), mat_ns_keep_missing, mat_ns_keep_missing)
    assert mat_ns_keep_missing["RESULT"]["created_count"] == 1
    assert mat_ns_keep_missing["RESULT"]["updated_count"] == 0
    assert len(mat_ns_keep_missing["RESULT"]["skipped_existing_assets"]) == 4
    assert mat_ops["deleted_expr"] == []
    assert mat_ops["inst_parents"] == [
        ("/Game/UEH_Studio/Materials/MI_NeonMat_02", "/Game/UEH_Studio/Materials/M_StudioNeon")
    ]

    # 移除一个实例的托管标签，模拟外部非工坊资产 -> 仅跳过该实例
    assets_db["/Game/UEH_Studio/Materials/MI_NeonMat_01"].metadata.clear()
    mat_ns3: dict[str, Any] = {"RESULT": {}}
    exec(compile(mat_code, "<mat_partial_prot>", "exec"), mat_ns3, mat_ns3)
    assert mat_ns3["RESULT"]["skipped_protected_assets"] == ["/Game/UEH_Studio/Materials/MI_NeonMat_01"]
    assert mat_ns3["RESULT"]["updated_count"] == 4

    # 全部改为外部受保护资产 -> 抛 PROTECTED_ASSET_EXISTS
    for asset in assets_db.values():
        asset.metadata.clear()
    mat_ns4: dict[str, Any] = {"RESULT": {}}
    with pytest.raises(RuntimeError, match="PROTECTED_ASSET_EXISTS"):
        exec(compile(mat_code, "<mat_all_prot>", "exec"), mat_ns4, mat_ns4)
    assert mat_ns4["RESULT"]["error_code"] == "PROTECTED_ASSET_EXISTS"

    # PIE 激活且 save_assets=True -> 脚本内兜底抛出 PIE_PERSISTENCE_BLOCKED
    game_world_state["world"] = object()
    pie_mat_code = compile_studio_bundle(
        {"recipe_id": "neon_material_pack", "params": {"save_assets": True}}
    )["python_code"]
    with pytest.raises(RuntimeError, match="PIE_PERSISTENCE_BLOCKED"):
        exec(compile(pie_mat_code, "<mat_pie>", "exec"), {"RESULT": {}}, None)

    # 3) lighting_rig 运行验证 PointLight (CANDELAS / color_temp) 与 PostProcessVolume (unbound / EV100 / Bloom)
    rig_code = compile_studio_bundle({"recipe_id": "lighting_rig"})["python_code"]
    rig_ns: dict[str, Any] = {"RESULT": {}}
    exec(compile(rig_code, "<rig_test>", "exec"), rig_ns, rig_ns)
    assert rig_ns["RESULT"]["created_count"] == 4
    rig_lights = [a for a in level_actors if a.actor_class is _PointLightCls and "UEH_Studio_LightRig" in a.tags]
    assert len(rig_lights) == 3
    for lt in rig_lights:
        assert lt._comp.intensity_units == "CANDELAS"
        assert lt._comp.props["use_temperature"] is True
        assert lt._comp.props["temperature"] == pytest.approx(6200.0)
    assert sorted(lt._comp.intensity for lt in rig_lights) == pytest.approx([140.0, 220.0, 320.0])

    rig_ppvs = [a for a in level_actors if a.actor_class is _PostProcessVolumeCls and "UEH_Studio_LightRig" in a.tags]
    assert len(rig_ppvs) == 1
    ppv = rig_ppvs[0]
    assert ppv.get_editor_property("unbound") is True
    pp_settings = ppv.get_editor_property("settings")
    assert pp_settings.props["override_auto_exposure_min_brightness"] is True
    assert pp_settings.props["auto_exposure_min_brightness"] == pytest.approx(1.6)
    assert pp_settings.props["override_auto_exposure_max_brightness"] is True
    assert pp_settings.props["auto_exposure_max_brightness"] == pytest.approx(2.4)
    assert pp_settings.props["override_bloom_intensity"] is True
    assert pp_settings.props["bloom_intensity"] == pytest.approx(0.30)

    # 4) sketch_blockout 运行验证生成 PointLight、PlayerStart 与 StaticMeshActor
    sketch_code = compile_studio_bundle(
        {"recipe_id": "sketch_blockout", "sketch": SAMPLE_SKETCHES[0]}
    )["python_code"]
    sketch_ns: dict[str, Any] = {"RESULT": {}}
    exec(compile(sketch_code, "<sketch_test>", "exec"), sketch_ns, sketch_ns)
    assert sketch_ns["RESULT"]["created_count"] > 10
    arena_spawns = [a for a in level_actors if a.actor_class is _PlayerStartCls and "UEH_Studio_Arena" in a.tags]
    arena_lights = [a for a in level_actors if a.actor_class is _PointLightCls and "UEH_Studio_Arena" in a.tags]
    assert len(arena_spawns) == 1
    assert len(arena_lights) == 1
    assert arena_lights[0]._comp.intensity_units == "CANDELAS"
    assert arena_lights[0]._comp.intensity == pytest.approx(320.0)


def test_topdown_coordinate_mapping_and_door_slicing_edge_cases() -> None:
    # 1. 北墙（水平向右 -800..800, y=500）无门洞时的 UE 坐标映射
    north_wall = {
        "id": "w_north",
        "kind": "wall",
        "x1": -800,
        "y1": 500,
        "x2": 800,
        "y2": 500,
        "thickness_cm": 30,
        "height_cm": 360,
        "tag": "north",
    }
    segs_no_door, attached0 = slice_wall_with_doors(north_wall, [])
    assert attached0 == []
    assert len(segs_no_door) == 1
    assert segs_no_door[0]["length_cm"] == pytest.approx(1600.0)
    assert segs_no_door[0]["is_lintel"] is False

    # 编译无门洞单墙验证 UE 映射（UE_X = origin_x + y = 500, UE_Y = origin_y + x = 0, Yaw = +90）
    plain_doc = {
        "mode": "topdown_xy",
        "grid_cm": 100,
        "origin_cm": [10, 20, 5],
        "primitives": [
            north_wall,
            {
                "id": "c1",
                "kind": "cover",
                "x": 100,
                "y": -200,
                "width_cm": 180,
                "depth_cm": 50,
                "height_cm": 115,
                "angle_deg": 0,
            },
            {
                "id": "sp1",
                "kind": "spawn",
                "x": -300,
                "y": -400,
                "z_cm": 100,
                "yaw_deg": 0,
            },
        ],
    }
    plain_bundle = compile_studio_bundle(
        {"recipe_id": "sketch_blockout", "params": {"floor_enabled": False}, "sketch": plain_doc}
    )
    cfg = _extract_embedded_cfg(plain_bundle["python_code"])
    actors = cfg["actors"]
    wall_actor = next(a for a in actors if a["kind"] == "wall")
    assert wall_actor["location"] == pytest.approx([10 + 500, 20 + 0, 5 + 180])
    assert wall_actor["rotation"] == pytest.approx([0.0, 90.0, 0.0])
    assert wall_actor["scale"] == pytest.approx([16.0, 0.3, 3.6])

    cover_actor = next(a for a in actors if a["kind"] == "cover")
    assert cover_actor["location"] == pytest.approx([10 - 200, 20 + 100, 5 + 57.5])
    assert cover_actor["rotation"] == pytest.approx([0.0, 0.0, 0.0])
    assert cover_actor["scale"] == pytest.approx([0.5, 1.8, 1.15])

    spawn_actor = next(a for a in actors if a["kind"] == "spawn")
    assert spawn_actor["location"] == pytest.approx([10 - 400, 20 - 300, 5 + 100])
    assert spawn_actor["rotation"] == pytest.approx([0.0, 0.0, 0.0])

    # 2. 单门洞 3 段切割（左实体 + 门楣 + 右实体）
    door_center = {"id": "d1", "kind": "door", "x": 0, "y": 500, "width_cm": 220, "height_cm": 260, "angle_deg": 0}
    segs_1, att_1 = slice_wall_with_doors(north_wall, [door_center])
    assert len(att_1) == 1
    assert len(segs_1) == 3
    lintels = [s for s in segs_1 if s["is_lintel"]]
    solids = [s for s in segs_1 if not s["is_lintel"]]
    assert len(lintels) == 1
    assert len(solids) == 2
    assert lintels[0]["length_cm"] == pytest.approx(220.0)
    assert lintels[0]["z_bottom_cm"] == pytest.approx(260.0)
    assert lintels[0]["height_cm"] == pytest.approx(100.0)
    assert sorted(round(s["length_cm"], 3) for s in solids) == [690.0, 690.0]

    # 3. 双门洞重叠合并
    d_overlap_a = {"id": "da", "kind": "door", "x": -40, "y": 500, "width_cm": 200, "height_cm": 260}
    d_overlap_b = {"id": "db", "kind": "door", "x": 40, "y": 500, "width_cm": 200, "height_cm": 260}
    segs_ov, att_ov = slice_wall_with_doors(north_wall, [d_overlap_a, d_overlap_b])
    assert len(att_ov) == 2
    assert all(s["length_cm"] > 0 and s["height_cm"] > 0 for s in segs_ov)
    lintels_ov = [s for s in segs_ov if s["is_lintel"]]
    assert len(lintels_ov) == 1
    assert lintels_ov[0]["length_cm"] == pytest.approx(280.0)

    # 4. 超宽门洞夹紧（500cm 墙上放 900cm 门洞 -> 夹紧到 480cm，保留正长度墙段）
    short_500 = {**north_wall, "x1": -250, "x2": 250}
    huge_door = {"id": "dh", "kind": "door", "x": 0, "y": 500, "width_cm": 900, "height_cm": 260}
    segs_huge, _ = slice_wall_with_doors(short_500, [huge_door])
    assert all(s["length_cm"] > 0 for s in segs_huge)
    lintel_huge = [s for s in segs_huge if s["is_lintel"]]
    assert len(lintel_huge) == 1
    assert lintel_huge[0]["length_cm"] == pytest.approx(480.0)

    # 5. 极短墙 (<=20cm) 不切割且安全保留
    tiny_wall = {**north_wall, "x1": 0, "x2": 18}
    segs_tiny, att_tiny = slice_wall_with_doors(tiny_wall, [door_center])
    assert att_tiny == []
    assert len(segs_tiny) == 1
    assert segs_tiny[0]["length_cm"] == pytest.approx(18.0)

    # 6. 孤立门洞回退与零长度墙段跳过告警
    orphan_doc = {
        "mode": "topdown_xy",
        "grid_cm": 100,
        "primitives": [
            north_wall,
            {"id": "w_zero", "kind": "wall", "x1": 10, "y1": 10, "x2": 10, "y2": 10},
            {"id": "d_orphan", "kind": "door", "x": 0, "y": -200, "width_cm": 200, "height_cm": 250, "angle_deg": 0},
        ],
    }
    norm_orphan, norm_warnings = normalize_sketch_document(orphan_doc)
    assert len([p for p in norm_orphan["primitives"] if p["kind"] == "wall"]) == 1
    assert any("零长度" in w for w in norm_warnings)

    orphan_bundle = compile_studio_bundle(
        {"recipe_id": "sketch_blockout", "params": {"floor_enabled": False}, "sketch": orphan_doc}
    )
    assert any("孤立门洞" in w for w in orphan_bundle["warnings"])
    orphan_cfg = _extract_embedded_cfg(orphan_bundle["python_code"])
    door_frame_parts = [a for a in orphan_cfg["actors"] if a["kind"] == "door_frame"]
    assert len(door_frame_parts) == 3

    # 7. 验证 sketch_blockout 的 default_wall_height_cm / default_wall_thickness_cm / default_door_height_cm 对缺省图元生效
    defaults_doc = {
        "mode": "topdown_xy",
        "grid_cm": 100,
        "primitives": [
            {"id": "w_def", "kind": "wall", "x1": -500, "y1": 0, "x2": 500, "y2": 0},
            {"id": "d_attached_def", "kind": "door", "x": 0, "y": 0, "width_cm": 200},
            {"id": "d_orphan_def", "kind": "door", "x": 0, "y": 400, "width_cm": 160},
            {"id": "w_explicit", "kind": "wall", "x1": -500, "y1": -300, "x2": 500, "y2": -300, "thickness_cm": 20, "height_cm": 300},
        ],
    }
    scaled_bundle = compile_studio_bundle(
        {
            "recipe_id": "sketch_blockout",
            "params": {
                "floor_enabled": False,
                "default_wall_height_cm": 480,
                "default_wall_thickness_cm": 55,
                "default_door_height_cm": 300,
            },
            "sketch": defaults_doc,
        }
    )
    scaled_cfg = _extract_embedded_cfg(scaled_bundle["python_code"])
    scaled_actors = scaled_cfg["actors"]
    def_walls = [a for a in scaled_actors if a["source_id"] == "w_def" and a["kind"] == "wall"]
    def_lintels = [a for a in scaled_actors if a["source_id"] == "w_def" and a["kind"] == "wall_lintel"]
    assert len(def_walls) == 2
    assert len(def_lintels) == 1
    assert def_walls[0]["scale"][1] == pytest.approx(0.55)
    assert def_walls[0]["scale"][2] == pytest.approx(4.80)
    assert def_walls[0]["location"][2] == pytest.approx(240.0)
    # 门楣：从 300 cm 到 480 cm，高度 180 cm，中心 Z = 390 cm
    assert def_lintels[0]["scale"][1] == pytest.approx(0.55)
    assert def_lintels[0]["scale"][2] == pytest.approx(1.80)
    assert def_lintels[0]["location"][2] == pytest.approx(390.0)

    # 孤立门洞默认高度=300、默认进深=max(40, 55)=55
    orphan_posts = [a for a in scaled_actors if a["source_id"] == "d_orphan_def" and a["label"].endswith("_left")]
    assert len(orphan_posts) == 1
    assert orphan_posts[0]["scale"][0] == pytest.approx(0.55)
    assert orphan_posts[0]["scale"][2] == pytest.approx(3.00)
    assert orphan_posts[0]["location"][2] == pytest.approx(150.0)

    # 显式指定了厚高的墙不被默认滑块覆盖
    exp_wall = next(a for a in scaled_actors if a["source_id"] == "w_explicit")
    assert exp_wall["scale"][1] == pytest.approx(0.20)
    assert exp_wall["scale"][2] == pytest.approx(3.00)

    # 8. bool / NaN / Inf / 非法 zone 校验
    for bad_val in (True, False, float("nan"), float("inf"), float("-inf")):
        with pytest.raises(StudioValidationError):
            normalize_sketch_document(
                {
                    "mode": "topdown_xy",
                    "primitives": [{"kind": "wall", "x1": bad_val, "y1": 0, "x2": 100, "y2": 0}],
                }
            )
    with pytest.raises(StudioValidationError):
        normalize_sketch_document(
            {
                "mode": "topdown_xy",
                "zones": [{"x": 0, "y": 0, "w": 0, "h": 100, "label": "bad"}],
            }
        )


def test_elevation_xz_wall_uses_pitch_and_compact_depth() -> None:
    elev_doc = {
        "mode": "elevation_xz",
        "grid_cm": 100,
        "origin_cm": [100, 200, 50],
        "primitives": [
            {
                "id": "beam_diag",
                "kind": "wall",
                "x1": 0,
                "y1": 100,
                "x2": 300,
                "y2": 400,
                "thickness_cm": 30,
                "height_cm": 500,  # 故意设大，验证立面绝不把墙高当成进深
            },
            {
                "id": "beam_custom_depth",
                "kind": "wall",
                "x1": -200,
                "y1": 300,
                "x2": 200,
                "y2": 300,
                "thickness_cm": 35,
                "depth_cm": 90,
            },
            {
                "id": "col_neg_y",
                "kind": "pillar",
                "x": -300,
                "y": -40,
                "radius_cm": 50,
                "height_cm": 400,
            },
            {
                "id": "cov_tilted",
                "kind": "cover",
                "x": 200,
                "y": 150,
                "width_cm": 120,
                "depth_cm": 60,
                "height_cm": 80,
                "angle_deg": 15,
            },
            {
                "id": "elev_door",
                "kind": "door",
                "x": 0,
                "y": 0,
                "width_cm": 200,
                "height_cm": 260,
            },
        ],
        "strokes": [
            {"id": "s1", "role": "silhouette", "color_hex": "#22d3ee", "points": [[-200, 300], [0, 500], [200, 300]]}
        ],
    }
    bundle = compile_studio_bundle(
        {"recipe_id": "sketch_blockout", "params": {"floor_enabled": True}, "sketch": elev_doc}
    )
    cfg = _extract_embedded_cfg(bundle["python_code"])
    actors = cfg["actors"]

    # strokes 绝不直出方块
    assert not any(a["kind"] == "stroke" for a in actors)

    diag = next(a for a in actors if a["source_id"] == "beam_diag")
    expected_len = math.hypot(300.0, 300.0)
    assert diag["location"] == pytest.approx([100 + 150, 200, 50 + 250])
    assert diag["rotation"] == pytest.approx([45.0, 0.0, 0.0])
    # thickness=30 < 40 -> compact depth_cm=40 (0.4), NOT height_cm=500
    assert diag["scale"] == pytest.approx([expected_len / 100.0, 0.4, 0.3])

    custom_beam = next(a for a in actors if a["source_id"] == "beam_custom_depth")
    assert custom_beam["scale"] == pytest.approx([4.0, 0.9, 0.35])
    assert custom_beam["rotation"] == pytest.approx([0.0, 0.0, 0.0])

    pillar = next(a for a in actors if a["source_id"] == "col_neg_y")
    assert pillar["location"] == pytest.approx([100 - 300, 200, 50 + 0.0 + 200.0])

    cov = next(a for a in actors if a["source_id"] == "cov_tilted")
    assert cov["location"] == pytest.approx([100 + 200, 200, 50 + 150])
    assert cov["rotation"] == pytest.approx([15.0, 0.0, 0.0])
    assert cov["scale"] == pytest.approx([1.2, 0.6, 0.8])

    door_parts = [a for a in actors if a["kind"] == "door_frame"]
    assert len(door_parts) == 3

    floor = next(a for a in actors if a["kind"] == "floor")
    assert floor["location"][2] == pytest.approx(50 - 10.0)
    assert floor["scale"][1] == pytest.approx(4.0)
    assert floor["scale"][2] == pytest.approx(0.2)


def test_injection_safety_in_prefix_labels_and_custom_blocks(tmp_path: Path) -> None:
    for bad_prefix in ("Arena'; import os; '", "bad prefix", "", "A" * 25, "foo/bar", "a\nb"):
        with pytest.raises(StudioValidationError):
            compile_studio_bundle({"recipe_id": "parametric_room", "params": {"prefix": bad_prefix}})

    evil_text = "x'; __import__('os').system('calc'); #\n\"quote\""
    evil_sketch = {
        "mode": "topdown_xy",
        "primitives": [{"kind": "wall", "x1": -200, "y1": 0, "x2": 200, "y2": 0, "tag": evil_text}],
        "zones": [{"x": -100, "y": -100, "w": 200, "h": 200, "label": evil_text}],
        "labels": [{"x": 0, "y": 50, "text": evil_text}],
    }

    store = StudioStore(tmp_path / "studio")
    custom = store.save_block(
        {
            "id": "custom_sec_test",
            "category": "guardrail",
            "title": "注入测试积木",
            "template": "前缀={prefix} 攻击={0.__class__.__init__.__globals__} 未闭合={unclosed",
        }
    )
    bundle = compile_studio_bundle(
        {
            "recipe_id": "sketch_blockout",
            "params": {"prefix": "Safe_01"},
            "sketch": evil_sketch,
            "enabled_block_ids": ["ue_idempotent_tx", custom["id"]],
            "intent_text": evil_text,
        },
        store=store,
    )
    assert "Safe_01" in bundle["prompt"]
    assert "{0.__class__.__init__.__globals__}" in bundle["prompt"]
    assert "{unclosed" in bundle["prompt"]
    assert bundle["ast_check"]["passed"] is True
    ast.parse(bundle["python_code"])
    SchemaValidator(strict_registry=False).validate(
        ToolCallRequest(
            call_id="inj_check",
            tool_name="execute_python",
            toolset="python_exec",
            arguments={"code": bundle["python_code"]},
        )
    )
    # _CFG 内不产生字符串拼接注入，原始标签安全经 Base64-JSON 还原
    cfg = _extract_embedded_cfg(bundle["python_code"])
    assert cfg["prefix"] == "Safe_01"


def test_ascii_summary_safe_charset_and_rdp_cap() -> None:
    dense_points = [[float(i * 15 - 900), math.sin(i * 0.25) * 400.0] for i in range(120)]
    sketch = {
        "mode": "topdown_xy",
        "world_width_cm": 2400,
        "world_depth_cm": 1600,
        "primitives": [
            {"kind": "wall", "x1": -800, "y1": 500, "x2": 800, "y2": 500},
            {"kind": "door", "x": 0, "y": 500},
            {"kind": "pillar", "x": -300, "y": 0},
            {"kind": "cover", "x": 200, "y": -150},
            {"kind": "light", "x": 0, "y": 0},
            {"kind": "spawn", "x": -600, "y": -400},
            {"kind": "target", "x": 600, "y": 300},
        ],
        "strokes": [{"id": "s_dense", "role": "silhouette", "points": dense_points}],
        "zones": [{"x": -500, "y": -300, "w": 400, "h": 300, "label": "战斗区"}],
        "labels": [{"x": 0, "y": 100, "text": "核心中轴"}],
    }
    summary = summarize_sketch(sketch)
    ascii_map = summary["ascii_map"]
    lines = ascii_map.split("\n")
    assert len(lines) == 18
    assert all(len(line) == 36 for line in lines)
    assert set(ascii_map).issubset(SAFE_ASCII_CHARS)
    assert "~" not in ascii_map
    assert "~" not in summary["markdown"]

    assert len(summary["strokes_summary"]) == 1
    stroke_info = summary["strokes_summary"][0]
    assert stroke_info["original_point_count"] == 120
    assert stroke_info["simplified_point_count"] <= 24
    assert len(stroke_info["points"]) <= 24


def test_actor_cap_enforced_at_200() -> None:
    ok_bundle = compile_studio_bundle(
        {"recipe_id": "prop_array", "params": {"pattern": "grid", "rows": 10, "cols": 20}}
    )
    assert ok_bundle["estimated_actor_count"] == 200

    with pytest.raises(StudioValidationError):
        compile_studio_bundle(
            {"recipe_id": "prop_array", "params": {"pattern": "grid", "rows": 11, "cols": 20}}
        )

    with pytest.raises(StudioValidationError):
        compile_studio_bundle(
            {"recipe_id": "prop_array", "params": {"pattern": "ring", "count": 201}}
        )


def test_handoff_context_explicitly_labels_sim_vs_live() -> None:
    sim_handoff = {
        "recipe_id": "parametric_room",
        "backend_mode": "sim",
        "prefix": "Room",
        "studio_tag": "UEH_Studio_Room",
        "created_count": 11,
        "bounds_cm": {"min": [-1000, -700, 0], "max": [1000, 700, 420]},
    }
    sim_bundle = compile_studio_bundle(
        {"recipe_id": "lighting_rig", "include_handoff": True, "handoff": sim_handoff}
    )
    assert "## 已就绪白盒上下文（请勿破坏）" in sim_bundle["prompt"]
    assert "Sim 仿真演练（尚未写入实机）" in sim_bundle["prompt"]
    assert "UE 5.8.4 实机已生成" not in sim_bundle["prompt"]

    live_handoff = {**sim_handoff, "backend_mode": "ue5_live"}
    live_bundle = compile_studio_bundle(
        {"recipe_id": "lighting_rig", "include_handoff": True, "handoff": live_handoff}
    )
    assert "## 已就绪白盒上下文（请勿破坏）" in live_bundle["prompt"]
    assert "UE 5.8.4 实机已生成" in live_bundle["prompt"]
    assert "Sim 仿真演练（尚未写入实机）" not in live_bundle["prompt"]

    no_handoff = compile_studio_bundle(
        {"recipe_id": "lighting_rig", "include_handoff": False, "handoff": live_handoff}
    )
    assert "## 已就绪白盒上下文（请勿破坏）" not in no_handoff["prompt"]


def test_studio_store_blocks_presets_and_png_security(tmp_path: Path) -> None:
    studio_root = tmp_path / ".harness" / "studio"
    store = StudioStore(studio_root)

    # 1. 惰性建目录
    assert not studio_root.exists()
    catalog = store.get_catalog()
    assert len(catalog["blocks"]) == 12
    assert store.list_presets() == []
    assert store.list_sketches() == []
    assert not studio_root.exists()

    # 2. 自定义文本块 CRUD、内置块改词、reset 与禁删内置块
    created = store.save_block(
        {
            "id": "my_custom_rule",
            "category": "ue_spec",
            "title": "自定义规则",
            "template": "使用 {prefix} 标签",
        }
    )
    assert created["builtin"] is False
    assert len(store.list_blocks()) == 13

    edited_builtin = store.save_block(
        {"id": "guard_tool_search", "template": "自定义改写后的工具发现文本"}
    )
    assert edited_builtin["builtin"] is True
    assert "自定义改写后的工具发现文本" in next(
        b["template"] for b in store.list_blocks() if b["id"] == "guard_tool_search"
    )

    with pytest.raises(StudioValidationError):
        store.delete_block("guard_tool_search")

    after_keep = store.reset_blocks(keep_custom=True)
    assert len(after_keep) == 13
    assert "自定义改写后的工具发现文本" not in next(
        b["template"] for b in after_keep if b["id"] == "guard_tool_search"
    )

    after_wipe = store.reset_blocks(keep_custom=False)
    assert len(after_wipe) == 12

    store.save_block({"id": "tmp_del", "category": "verify", "title": "删", "template": "ok"})
    assert store.delete_block("tmp_del")["deleted"] is True

    with pytest.raises(StudioValidationError):
        store.save_block({"category": "verify", "title": "过长", "template": "X" * 4097})

    # 3. 预设 CRUD 与 512 KiB 上限拒收
    saved_preset = store.save_preset(
        {
            "id": "arena_v1",
            "name": "回字形靶场方案",
            "recipe_id": "sketch_blockout",
            "params": {"prefix": "Arena"},
            "sketch": SAMPLE_SKETCHES[0],
        }
    )
    assert saved_preset["id"] == "arena_v1"
    assert len(store.list_presets()) == 1
    assert store.delete_preset("arena_v1")["deleted"] is True
    assert store.list_presets() == []

    oversize_preset = {
        "id": "too_big",
        "name": "超大预设",
        "recipe_id": "parametric_room",
        "intent_text": "Z" * (513 * 1024),
    }
    with pytest.raises(StudioValidationError):
        store.save_preset(oversize_preset)

    # 4. PNG 合法校验（1x1 PNG 数据 URL 与 raw base64）
    png_1x1 = _make_png_bytes(1, 1)
    b64_1x1 = base64.b64encode(png_1x1).decode("ascii")
    saved_png = store.save_sketch_png(
        {
            "image_data_url": f"data:image/png;base64,{b64_1x1}",
            "mode": "topdown_xy",
            "label": "合法图",
        }
    )
    assert saved_png["width"] == 1
    assert saved_png["height"] == 1
    resolved = store.resolve_sketch_path(saved_png["filename"])
    assert resolved is not None
    assert resolved[0].is_file()
    atts = store.build_chat_attachments([saved_png["sketch_id"]])
    assert len(atts) == 1
    assert atts[0]["width"] == 1 and atts[0]["height"] == 1

    # 非法魔数 / 截断 / 0 宽 / 9000 宽 / 超 4 MiB
    bad_payloads = [
        base64.b64encode(b"NOT_A_PNG_HEADER_1234567890").decode("ascii"),
        base64.b64encode(b"\x89PNG\r\n\x1a\n\x00\x00").decode("ascii"),
        base64.b64encode(_make_png_bytes(0, 10)).decode("ascii"),
        base64.b64encode(_make_png_bytes(9000, 10)).decode("ascii"),
        base64.b64encode(_make_png_bytes(1, 1, payload_pad=4 * 1024 * 1024)).decode("ascii"),
    ]
    for bad_b64 in bad_payloads:
        with pytest.raises(StudioValidationError):
            store.save_sketch_png({"image_base64": bad_b64})

    # 5. 路径穿越拒收
    for traversal in ("../secret.png", "a/b.png", "a\\b.png", "bad\x00.png", ".."):
        with pytest.raises(StudioValidationError):
            store.resolve_sketch_path(traversal)
        with pytest.raises(StudioValidationError):
            store.delete_sketch(traversal)
        with pytest.raises(StudioValidationError):
            store.delete_block(traversal)
        with pytest.raises(StudioValidationError):
            store.delete_preset(traversal)
        with pytest.raises(StudioValidationError):
            store.build_chat_attachments([traversal])

    # 6. 62 张 LRU 淘汰保留 60 张（含最初那 1 张共 62+ 次测试，清理后再测纯净 62 张）
    store.delete_sketch(saved_png["filename"])
    created_ids: list[str] = []
    for i in range(62):
        res = store.save_sketch_png(
            {
                "sketch_id": f"sketch_lru_{i:04d}_test",
                "image_base64": b64_1x1,
                "mode": "topdown_xy",
            }
        )
        created_ids.append(res["sketch_id"])

    remaining = store.list_sketches()
    assert len(remaining) == 60
    png_files = list(store.sketches_dir.glob("*.png"))
    assert len(png_files) == 60
    assert store.resolve_sketch_path(created_ids[0]) is None
    assert store.resolve_sketch_path(created_ids[1]) is None
    assert store.resolve_sketch_path(created_ids[2]) is not None
    assert store.resolve_sketch_path(created_ids[61]) is not None


def test_summarize_sketch_coordinate_mapping_and_elevation_max_z() -> None:
    # 1. topdown_xy 明确区分画布 x/y 与 UE_X/UE_Y 映射并在三大段给出换算坐标
    topdown_doc = {
        "mode": "topdown_xy",
        "grid_cm": 100,
        "origin_cm": [100, 200, 50],
        "primitives": [
            {"id": "w1", "kind": "wall", "x1": -200, "y1": 300, "x2": 200, "y2": 300},
        ],
        "strokes": [
            {"id": "st1", "role": "silhouette", "points": [[-100, 50], [150, 250]]},
        ],
        "zones": [
            {"id": "z1", "x": -300, "y": 100, "w": 400, "h": 200, "label": "射击区"},
        ],
        "labels": [
            {"id": "lb1", "x": 120, "y": -80, "text": "主入口"},
        ],
    }
    td_sum = summarize_sketch(topdown_doc)
    td_md = td_sum["markdown"]
    assert "~" not in td_md
    assert "UE_X = origin_x + 画布 y" in td_md
    assert "UE_Y = origin_y + 画布 x" in td_md
    # 分区换算：画布 x=[-300, 100], 画布 y=[100, 300] -> UE_X=[200, 400], UE_Y=[-100, 300]
    assert "画布 x" in td_md and "画布 y" in td_md
    assert "UE_X" in td_md and "UE_Y" in td_md
    assert "[200.0, 400.0]" in td_md
    assert "[-100.0, 300.0]" in td_md
    # 笔划点 (-100, 50) -> UE_X=150.0, UE_Y=100.0；标注 (120, -80) -> UE_X=20.0, UE_Y=320.0
    assert "150.0" in td_md and "320.0" in td_md

    # 2. elevation_xz 下按图元实际几何顶高累加 max_z 且不被 world_depth_cm 误截断
    elev_pillar_doc = {
        "mode": "elevation_xz",
        "grid_cm": 100,
        "world_width_cm": 2000,
        "world_depth_cm": 1000,
        "origin_cm": [10, 20, 50],
        "primitives": [
            {"id": "p_high", "kind": "pillar", "x": 100, "y": 800, "radius_cm": 40, "height_cm": 400},
        ],
        "strokes": [
            {"id": "st_el", "role": "silhouette", "points": [[0, 600], [200, 900]]},
        ],
        "zones": [
            {"id": "z_el", "x": -200, "y": 100, "w": 500, "h": 700, "label": "高空立面"},
        ],
        "labels": [
            {"id": "lb_el", "x": 100, "y": 850, "text": "柱顶标注"},
        ],
    }
    el_sum = summarize_sketch(elev_pillar_doc)
    assert el_sum["bounds_cm"]["max"][2] >= 1200.0
    assert el_sum["bounds_cm"]["max"][2] == pytest.approx(1250.0)
    el_md = el_sum["markdown"]
    assert "~" not in el_md
    assert "UE_X = origin_x + 画布 x" in el_md
    assert "UE_Z = origin_z + max(0, 画布 y)" in el_md
    assert "UE_Z" in el_md

    # wall / door / cover 在 elevation_xz 下的几何顶高亦不被 world_depth_cm=1000 截断
    elev_all_doc = {
        "mode": "elevation_xz",
        "world_depth_cm": 1000,
        "origin_cm": [0, 0, 50],
        "primitives": [
            {"id": "w_high", "kind": "wall", "x1": -200, "y1": 1100, "x2": 200, "y2": 1200, "thickness_cm": 40},
            {"id": "d_high", "kind": "door", "x": 0, "y": 900, "width_cm": 180, "height_cm": 320},
            {"id": "c_high", "kind": "cover", "x": 300, "y": 1220, "width_cm": 120, "height_cm": 160},
        ],
    }
    # door 顶 = 900 + 320 + 25 = 1245; cover 顶 = 1220 + 80 = 1300; 加 oz=50 -> 1350.0
    assert summarize_sketch(elev_all_doc)["bounds_cm"]["max"][2] == pytest.approx(1350.0)


def test_neon_material_pack_null_create_asset_and_mixed_skip_protection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sys
    import types

    class _FakeColor:
        def __init__(self, r: float = 1.0, g: float = 1.0, b: float = 1.0, a: float = 1.0) -> None:
            self.r, self.g, self.b, self.a = r, g, b, a

    class _FakeAsset:
        def __init__(self, path: str) -> None:
            self.path = path
            self.metadata: dict[str, str] = {}

        def set_editor_property(self, _k: str, _v: Any) -> None:
            pass

    assets_db: dict[str, _FakeAsset] = {}
    null_targets: set[str] = {"MI_NeonMat_02"}

    class _ScopedTx:
        def __init__(self, _label: str) -> None:
            pass

        def __enter__(self) -> "_ScopedTx":
            return self

        def __exit__(self, *_args: Any) -> bool:
            return False

    class _EditorAssetLibrary:
        @staticmethod
        def load_asset(path: str) -> Any:
            return assets_db.get(path)

        @staticmethod
        def does_asset_exist(path: str) -> bool:
            return path in assets_db

        @staticmethod
        def set_metadata_tag(asset: _FakeAsset, key: str, val: str) -> None:
            asset.metadata[key] = val

        @staticmethod
        def get_metadata_tag(asset: _FakeAsset, key: str) -> str:
            return asset.metadata.get(key, "")

        @staticmethod
        def save_asset(path: str, only_if_is_dirty: bool = False) -> bool:
            return path in assets_db

    class _MatEditLib:
        @staticmethod
        def delete_all_material_expressions(_asset: Any) -> None:
            pass

        @staticmethod
        def create_material_expression(_asset: Any, _cls: Any, _x: int, _y: int) -> _FakeAsset:
            return _FakeAsset("expr")

        @staticmethod
        def connect_material_property(*_args: Any) -> None:
            pass

        @staticmethod
        def connect_material_expressions(*_args: Any) -> None:
            pass

        @staticmethod
        def recompile_material(_asset: Any) -> None:
            pass

        @staticmethod
        def set_material_instance_parent(*_args: Any) -> None:
            pass

        @staticmethod
        def set_material_instance_vector_parameter_value(*_args: Any) -> None:
            pass

        @staticmethod
        def set_material_instance_scalar_parameter_value(*_args: Any) -> None:
            pass

        @staticmethod
        def update_material_instance(*_args: Any) -> None:
            pass

    class _AssetTools:
        def create_asset(self, name: str, folder: str, _cls: Any, _factory: Any) -> _FakeAsset | None:
            if name in null_targets:
                return None
            path = f"{folder}/{name}"
            a = _FakeAsset(path)
            assets_db[path] = a
            return a

    fake_unreal = types.SimpleNamespace(
        UnrealEditorSubsystem=type("_UE", (), {"get_game_world": staticmethod(lambda: None)}),
        ScopedEditorTransaction=_ScopedTx,
        EditorAssetLibrary=_EditorAssetLibrary,
        MaterialEditingLibrary=_MatEditLib,
        AssetToolsHelpers=types.SimpleNamespace(get_asset_tools=lambda: _AssetTools()),
        LinearColor=_FakeColor,
        Material=object,
        MaterialFactoryNew=lambda: object(),
        MaterialInstanceConstant=object,
        MaterialInstanceConstantFactoryNew=lambda: object(),
        MaterialExpressionVectorParameter=object,
        MaterialExpressionScalarParameter=object,
        MaterialExpressionMultiply=object,
        MaterialProperty=types.SimpleNamespace(
            MP_BASE_COLOR="BC", MP_METALLIC="MET", MP_ROUGHNESS="RGH", MP_EMISSIVE_COLOR="EM"
        ),
        log=lambda _msg: None,
        get_editor_subsystem=lambda cls: cls(),
    )
    monkeypatch.setitem(sys.modules, "unreal", fake_unreal)

    # 1. create_asset 对某个实例返回 None -> 不虚报 created_count，也不崩溃
    mat_code = compile_studio_bundle({"recipe_id": "neon_material_pack"})["python_code"]
    ns_partial_none: dict[str, Any] = {"RESULT": {}}
    exec(compile(mat_code, "<mat_partial_none>", "exec"), ns_partial_none, ns_partial_none)
    assert ns_partial_none["RESULT"]["created_count"] == 4
    assert "/Game/UEH_Studio/Materials/MI_NeonMat_02" not in ns_partial_none["RESULT"]["assets_created"]

    # 2. create_asset 对母材质返回 None -> 不计入 created_count
    assets_db.clear()
    null_targets.clear()
    null_targets.add("M_StudioNeon")
    ns_base_none: dict[str, Any] = {"RESULT": {}}
    exec(compile(mat_code, "<mat_base_none>", "exec"), ns_base_none, ns_base_none)
    assert ns_base_none["RESULT"]["created_count"] == 0
    assert ns_base_none["RESULT"]["assets_created"] == []

    # 3. clean_previous=False 且同时存在既有托管资产（skipped_existing）与外部受保护资产（skipped_protected）时
    #    绝不误抛 PROTECTED_ASSET_EXISTS
    assets_db.clear()
    null_targets.clear()
    exec(compile(mat_code, "<mat_seed>", "exec"), {"RESULT": {}}, None)
    # 取消其中一个实例的托管标签，使其成为外部受保护资产
    assets_db["/Game/UEH_Studio/Materials/MI_NeonMat_01"].metadata.clear()
    keep_code = compile_studio_bundle(
        {"recipe_id": "neon_material_pack", "params": {"clean_previous": False}}
    )["python_code"]
    ns_mixed: dict[str, Any] = {"RESULT": {}}
    exec(compile(keep_code, "<mat_mixed_skip>", "exec"), ns_mixed, ns_mixed)
    assert ns_mixed["RESULT"]["created_count"] == 0
    assert ns_mixed["RESULT"]["updated_count"] == 0
    assert "/Game/UEH_Studio/Materials/MI_NeonMat_01" in ns_mixed["RESULT"]["skipped_protected_assets"]
    assert "/Game/UEH_Studio/Materials/M_StudioNeon" in ns_mixed["RESULT"]["skipped_existing_assets"]


def test_compile_dedupes_enabled_block_ids_and_sanitizes_handoff_count() -> None:
    bundle = compile_studio_bundle(
        {
            "recipe_id": "parametric_room",
            "enabled_block_ids": [
                "guard_tool_search",
                "guard_tool_search",
                "verify_readback",
                "guard_tool_search",
            ],
            "include_handoff": True,
            "handoff": {
                "backend_mode": "sim",
                "prefix": "Arena",
                "studio_tag": "UEH_Studio_Arena",
                "created_count": "12\n## 注入标题~坏字符",
                "bounds_cm": {"min": [0, 0, 0], "max": [100, 100, 100]},
            },
        }
    )
    prompt = bundle["prompt"]
    assert prompt.count("**[渐进式 4 元工具发现]**") == 1
    assert prompt.count("**[L4 写后回读校验]**") == 1
    assert "\n## 注入标题" not in prompt
    assert "~" not in prompt
    tag_line = next(line for line in prompt.splitlines() if "白盒标签锁" in line)
    assert "12 ## 注入标题～坏字符" in tag_line


def test_multifloor_normalization_limits_and_backward_compat() -> None:
    # 旧单层草图缺省自动补齐 F1，兼容默认墙高
    norm, warns = normalize_sketch_document(
        {
            "mode": "topdown_xy",
            "primitives": [{"id": "w1", "kind": "wall", "x1": -200, "y1": 0, "x2": 200, "y2": 0}],
        },
        default_wall_height_cm=420.0,
    )
    assert warns == []
    assert len(norm["floors"]) == 1
    assert norm["floors"][0]["id"] == "F1"
    assert norm["floors"][0]["elevation_cm"] == 0.0
    assert norm["floors"][0]["height_cm"] == 420.0
    assert norm["active_floor_id"] == "F1"
    assert norm["primitives"][0]["floor_id"] == "F1"
    assert norm["primitives"][0]["height_cm"] == 420.0

    # 支持地下室负标高 + 按标高升序排列 + 缺省墙高跟随所在楼层层高
    mf, mf_warns = normalize_sketch_document(
        {
            "mode": "topdown_xy",
            "active_floor_id": "F2",
            "floors": [
                {"id": "F2", "name": "2F 二层", "elevation_cm": 360, "height_cm": 300, "has_slab": True},
                {"id": "B1", "name": "B1 地下室", "elevation_cm": -320, "height_cm": 320, "has_slab": True},
                {"id": "F1", "name": "1F 首层", "elevation_cm": 0, "height_cm": 360, "has_slab": True},
            ],
            "primitives": [
                {"id": "w_b1", "kind": "wall", "floor_id": "B1", "x1": 0, "y1": 0, "x2": 400, "y2": 0},
                {"id": "w_f2", "kind": "wall", "floor_id": "F2", "x1": 0, "y1": 0, "x2": 400, "y2": 0},
                {"id": "w_orphan", "kind": "wall", "floor_id": "NO_SUCH", "x1": 0, "y1": 200, "x2": 400, "y2": 200},
            ],
        }
    )
    assert [f["id"] for f in mf["floors"]] == ["B1", "F1", "F2"]
    by_id = {p["id"]: p for p in mf["primitives"]}
    assert by_id["w_b1"]["height_cm"] == 320.0
    assert by_id["w_f2"]["height_cm"] == 300.0
    assert by_id["w_orphan"]["floor_id"] == "F1"
    assert len(mf_warns) == 1

    # 超过 8 层拒绝
    too_many = [{"id": f"F{i}", "name": f"{i}F", "elevation_cm": i * 350, "height_cm": 350} for i in range(1, 10)]
    with pytest.raises(StudioValidationError) as exc_info:
        normalize_sketch_document({"mode": "topdown_xy", "floors": too_many})
    assert exc_info.value.code == "FLOOR_LIMIT_EXCEEDED"

    # 重复楼层 ID 或空列表拒绝
    with pytest.raises(StudioValidationError):
        normalize_sketch_document({"mode": "topdown_xy", "floors": []})
    with pytest.raises(StudioValidationError):
        normalize_sketch_document(
            {
                "mode": "topdown_xy",
                "floors": [
                    {"id": "F1", "name": "1F", "elevation_cm": 0, "height_cm": 350},
                    {"id": "F1", "name": "1F dup", "elevation_cm": 350, "height_cm": 350},
                ],
            }
        )


def _extract_cfg(python_code: str) -> dict[str, Any]:
    m = re.search(r'b64decode\("([A-Za-z0-9+/=]+)"\)', python_code)
    assert m is not None, "Generated script missing base64 _CFG payload"
    return json.loads(base64.b64decode(m.group(1)).decode("utf-8"))


def test_multifloor_door_isolation_and_floor_scope_cleanup(monkeypatch: pytest.MonkeyPatch) -> None:
    sketch = {
        "mode": "topdown_xy",
        "active_floor_id": "F2",
        "floors": [
            {"id": "F1", "name": "1F 底层", "elevation_cm": 0, "height_cm": 360, "has_slab": True},
            {"id": "F2", "name": "2F 二层", "elevation_cm": 360, "height_cm": 320, "has_slab": True},
        ],
        "primitives": [
            # 1F 北墙（无门）
            {"id": "w_f1", "kind": "wall", "floor_id": "F1", "x1": -500, "y1": 400, "x2": 500, "y2": 400},
            # 2F 在完全相同 XY 位置放门洞（但 2F 没有墙）——绝不能切开 1F 的墙！
            {"id": "d_f2", "kind": "door", "floor_id": "F2", "x": 0, "y": 400, "width_cm": 200, "height_cm": 240},
            # 2F 东墙
            {"id": "w_f2", "kind": "wall", "floor_id": "F2", "x1": 500, "y1": -300, "x2": 500, "y2": 300},
        ],
    }

    bundle_all = compile_studio_bundle(
        {"recipe_id": "sketch_blockout", "params": {"prefix": "Tower", "floor_scope": "all"}, "sketch": sketch}
    )
    assert bundle_all["ast_check"]["passed"] is True
    cfg_all = _extract_cfg(bundle_all["python_code"])
    assert cfg_all.get("clean_floor_tag") in (None, "")
    f1_walls = [a for a in cfg_all["actors"] if a["source_id"] == "w_f1"]
    assert len(f1_walls) == 1  # 1F 墙未被 2F 门洞切割！
    assert f1_walls[0]["location"][2] == pytest.approx(180.0)
    assert "UEH_Floor_F1" in f1_walls[0]["extra_tags"]
    assert "UEH_Studio_Tower_F1" in f1_walls[0]["extra_tags"]
    f2_walls = [a for a in cfg_all["actors"] if a["source_id"] == "w_f2"]
    assert len(f2_walls) == 1
    assert f2_walls[0]["location"][2] == pytest.approx(360.0 + 160.0)
    assert any("孤立门洞" in w for w in bundle_all["warnings"])

    # 仅直出当前层 (F2)：只包含 F2 Actor，且清理锁限定 UEH_Floor_F2（绝不误删 F1）
    bundle_active = compile_studio_bundle(
        {"recipe_id": "sketch_blockout", "params": {"prefix": "Tower", "floor_scope": "active"}, "sketch": sketch}
    )
    cfg_act = _extract_cfg(bundle_active["python_code"])
    assert cfg_act["clean_floor_tag"] == "UEH_Floor_F2"
    assert all("UEH_Floor_F2" in a["extra_tags"] for a in cfg_act["actors"])
    assert not any(a["source_id"] == "w_f1" for a in cfg_act["actors"])

    # 用 fake_unreal 实测 clean_floor_tag 只删 F2 旧 Actor、保留 F1 旧 Actor
    class _StubActor:
        def __init__(self, label: str, tags: list[str]) -> None:
            self._label = label
            self.tags = list(tags)
            self.static_mesh_component = type("_C", (), {"set_static_mesh": lambda self, m: None})()

        def modify(self) -> None:
            pass

        def set_actor_scale3d(self, _v: object) -> None:
            pass

        def set_actor_label(self, lb: str) -> None:
            self._label = lb

        def get_actor_label(self) -> str:
            return self._label

        def get_path_name(self) -> str:
            return f"/Game/Test:{self._label}"

    kept_f1 = _StubActor("OldF1", ["UEH_Studio", "UEH_Studio_Tower", "UEH_Floor_F1"])
    old_f2 = _StubActor("OldF2", ["UEH_Studio", "UEH_Studio_Tower", "UEH_Floor_F2"])
    level_actors = [kept_f1, old_f2]

    class _Sub:
        def get_all_level_actors(self) -> list[_StubActor]:
            return list(level_actors)

        def destroy_actor(self, a: _StubActor) -> bool:
            if a in level_actors:
                level_actors.remove(a)
                return True
            return False

        def spawn_actor_from_class(self, _cls: object, _loc: object, _rot: object) -> _StubActor:
            obj = _StubActor("New", [])
            level_actors.append(obj)
            return obj

    class _Tx:
        def __init__(self, _label: str) -> None:
            pass

        def __enter__(self) -> None:
            pass

        def __exit__(self, *_a: object) -> None:
            pass

    fake_ue = type(
        "unreal",
        (),
        {
            "EditorActorSubsystem": object,
            "StaticMeshActor": object,
            "PointLight": object,
            "PlayerStart": object,
            "PostProcessVolume": object,
            "Vector": lambda x=0, y=0, z=0: (x, y, z),
            "Rotator": lambda pitch=0, yaw=0, roll=0: (pitch, yaw, roll),
            "ScopedEditorTransaction": _Tx,
            "EditorAssetLibrary": type("EAL", (), {"load_asset": staticmethod(lambda _p: object())}),
            "get_editor_subsystem": staticmethod(lambda _t: _Sub()),
            "log": staticmethod(lambda _m: None),
        },
    )
    import sys

    monkeypatch.setitem(sys.modules, "unreal", fake_ue)
    ns: dict[str, Any] = {"unreal": fake_ue, "RESULT": {}}
    exec(compile(bundle_active["python_code"], "<test_floor_scope>", "exec"), ns, ns)
    assert kept_f1 in level_actors
    assert old_f2 not in level_actors
    assert ns["RESULT"]["removed_count"] == 1


def test_custom_semantic_element_placeholder_toggle_and_summary() -> None:
    # 名称为空必须拒绝
    with pytest.raises(StudioValidationError) as exc_info:
        normalize_sketch_document(
            {
                "mode": "topdown_xy",
                "primitives": [{"id": "c0", "kind": "custom", "name": "   ", "x": 0, "y": 0}],
            }
        )
    assert exc_info.value.code == "INVALID_CUSTOM_NAME"

    sketch = {
        "mode": "topdown_xy",
        "floors": [
            {"id": "F1", "name": "1F 大厅", "elevation_cm": 0, "height_cm": 360, "has_slab": True},
            {"id": "F2", "name": "2F 观景台", "elevation_cm": 360, "height_cm": 340, "has_slab": True},
        ],
        "primitives": [
            {
                "id": "c_stair",
                "kind": "custom",
                "floor_id": "F1",
                "name": "旋转楼梯",
                "note": "连接 1F 到 2F",
                "x": 200,
                "y": 100,
                "width_cm": 180,
                "depth_cm": 180,
                "height_cm": 360,
            },
            {
                "id": "c_holo",
                "kind": "custom",
                "floor_id": "F2",
                "name": "全息投影台",
                "x": -100,
                "y": 50,
            },
        ],
    }

    # 默认 spawn_custom_placeholders=True：生成带 UEH_Custom 标签占位块
    b_on = compile_studio_bundle({"recipe_id": "sketch_blockout", "sketch": sketch})
    assert b_on["ast_check"]["passed"] is True
    cfg_on = _extract_cfg(b_on["python_code"])
    custom_actors = [a for a in cfg_on["actors"] if a["kind"] == "custom"]
    assert len(custom_actors) == 2
    stair_actor = next(a for a in custom_actors if a["source_id"] == "c_stair")
    assert "UEH_Custom" in stair_actor["extra_tags"]
    assert "UEH_Custom_旋转楼梯" in stair_actor["extra_tags"]
    assert stair_actor["location"] == [100.0, 200.0, 180.0]
    holo_actor = next(a for a in custom_actors if a["source_id"] == "c_holo")
    assert holo_actor["location"][2] == pytest.approx(360.0 + 60.0)

    # 摘要含按楼层分段 ASCII（使用 @ 符号且零半角 ~）与自定义元素清单
    summary = b_on["sketch_summary"]
    assert summary["counts"]["customs"] == 2
    assert len(summary["floors_summary"]) == 2
    assert "@" in summary["floors_summary"][0]["ascii_map"]
    assert "@" in summary["floors_summary"][1]["ascii_map"]
    assert "旋转楼梯" in summary["markdown"]
    assert "全息投影台" in summary["markdown"]
    assert "UEH_Custom_旋转楼梯" in summary["markdown"]
    assert "~" not in summary["markdown"]

    # spawn_custom_placeholders=False：不生成占位块，仅写进提示词
    b_off = compile_studio_bundle(
        {
            "recipe_id": "sketch_blockout",
            "params": {"spawn_custom_placeholders": False},
            "sketch": sketch,
        }
    )
    cfg_off = _extract_cfg(b_off["python_code"])
    assert [a for a in cfg_off["actors"] if a["kind"] == "custom"] == []
    assert "旋转楼梯" in b_off["prompt"]
    assert any("自定义元素" in w for w in b_off["warnings"])

