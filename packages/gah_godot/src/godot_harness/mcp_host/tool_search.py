"""Godot 4.x MCP Tool Search Host（4 元工具 + 16 语义工具集 / 58 工具 + Token 压缩统计 + 系统通道隔离）。"""

from __future__ import annotations

import dataclasses
import json
import math
from typing import Any

from gah_core.mcp_host.hints import (
    suggest_tool_names,
    with_hint,
)
from gah_core.readback import (
    ReadbackLevel,
    compact_tool_response,
    parse_readback_level,
)
from godot_harness.config import HarnessConfig
from godot_harness.gateway.orchestrator import HarnessOrchestrator
from godot_harness.gateway.schema_validator import SchemaValidator
from godot_harness.models import ToolCallRequest
from godot_harness.transactions.tx_middleware import TransactionMiddleware

HIDDEN_SYSTEM_TOOLS: frozenset[str] = frozenset(
    {"health", "acquire_lease", "release_lease", "tasks_snapshot", "log_tail"}
)

# 仅对真正的参数 Schema 校验失败附带 expected_schema，安全护栏/审批/熔断/静默空操作原样保留
_ARG_VALIDATION_ERROR_CODES: frozenset[str] = frozenset({"INVALID_SCHEMA"})


def _is_hidden_system_tool_ref(name: str) -> bool:
    norm = name.strip().lower().replace("\\", "/")
    if norm in HIDDEN_SYSTEM_TOOLS or norm.strip("/") in HIDDEN_SYSTEM_TOOLS:
        return True
    if "api/system-tools" in norm or "system-tools" in norm or "system_tools" in norm:
        return True
    return False


META_TOOLS: tuple[dict[str, Any], ...] = (
    {
        "name": "list_toolsets",
        "description": "List available Godot 4.x semantic toolsets (compact index).",
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "describe_toolsets",
        "description": "Describe tools belonging to one or more named Godot toolsets.",
        "inputSchema": {
            "type": "object",
            "required": ["toolsets"],
            "properties": {
                "toolsets": {
                    "type": "array",
                    "items": {"type": "string"},
                }
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "describe_tools",
        "description": "Return full JSON inputSchema for requested Godot tools.",
        "inputSchema": {
            "type": "object",
            "required": ["tools"],
            "properties": {
                "tools": {
                    "type": "array",
                    "items": {"type": "string"},
                }
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "call_tool",
        "description": "Invoke a Godot tool through the 5-layer Harness orchestrator.",
        "inputSchema": {
            "type": "object",
            "required": ["name"],
            "properties": {
                "name": {"type": "string"},
                "toolset": {"type": "string"},
                "arguments": {"type": "object"},
                "batch_count": {"type": "integer", "minimum": 1},
                "is_homogeneous": {"type": "boolean"},
                "approval_token": {"type": "string"},
            },
            "additionalProperties": True,
        },
    },
)


def _tool(
    name: str,
    description: str,
    properties: dict[str, Any] | None = None,
    required: list[str] | None = None,
) -> dict[str, Any]:
    schema: dict[str, Any] = {
        "type": "object",
        "properties": properties or {},
        "additionalProperties": True,
    }
    if required:
        schema["required"] = required
    return {
        "name": name,
        "description": description,
        "inputSchema": schema,
    }


CANONICAL_TOOLSETS: dict[str, dict[str, Any]] = {
    "scene_3d": {
        "description": "Godot 3D scene tree, Node3D/CSG spawning, transforms, and properties (Y-up right-handed meters).",
        "tools": [
            _tool("spawn_node_3d", "Spawn a 3D node under parent_path in the active scene.", {"parent_path": {"type": "string"}, "node_name": {"type": "string"}, "node_type": {"type": "string"}, "position": {"type": "array", "items": {"type": "number"}}}, ["parent_path", "node_name", "node_type"]),
            _tool("set_node_3d_transform", "Set 3D position, rotation_degrees, and non-zero scale on a Node3D.", {"node_path": {"type": "string"}, "position": {"type": "array"}, "rotation_degrees": {"type": "array"}, "scale": {"type": "array"}}, ["node_path"]),
            _tool("create_csg_node", "Create a CSGBox3D, CSGCylinder3D, or CSGPolygon3D primitive.", {"parent_path": {"type": "string"}, "node_name": {"type": "string"}, "csg_type": {"type": "string"}, "size": {"type": "array"}}, ["parent_path", "node_name", "csg_type"]),
            _tool("build_csg_boolean", "Build a CSGCombiner3D union/subtraction boolean assembly.", {"parent_path": {"type": "string"}, "combiner_name": {"type": "string"}, "operations": {"type": "array"}, "use_collision": {"type": "boolean"}}, ["parent_path", "combiner_name", "operations"]),
            _tool("set_node_property", "Transactionally set a property on a Godot node with readback.", {"node_path": {"type": "string"}, "property_name": {"type": "string"}, "value": {}}, ["node_path", "property_name"]),
            _tool("batch_spawn_nodes_3d", "Batch spawn homogeneous 3D nodes in one serial execution.", {"parent_path": {"type": "string"}, "items": {"type": "array"}}, ["parent_path", "items"]),
            _tool("get_scene_tree", "Inspect the active Godot scene node tree and metadata.", {"root_path": {"type": "string"}, "max_depth": {"type": "integer"}}),
        ],
    },
    "scene_2d": {
        "description": "Godot 2D scene authoring: Node2D, Polygon2D, TileMapLayer, StaticBody2D collision (Y-down pixels).",
        "tools": [
            _tool("spawn_node_2d", "Spawn a 2D node under parent_path (use TileMapLayer, never TileMap).", {"parent_path": {"type": "string"}, "node_name": {"type": "string"}, "node_type": {"type": "string"}, "position_2d": {"type": "array"}}, ["parent_path", "node_name", "node_type"]),
            _tool("set_node_2d_transform", "Set 2D position_2d, rotation_degrees, and non-zero scale_2d.", {"node_path": {"type": "string"}, "position_2d": {"type": "array"}, "rotation_degrees": {"type": "number"}, "scale_2d": {"type": "array"}}, ["node_path"]),
            _tool("create_polygon_2d", "Create a Polygon2D shape with optional color and UV points.", {"parent_path": {"type": "string"}, "node_name": {"type": "string"}, "polygon": {"type": "array"}, "color": {"type": "array"}}, ["parent_path", "node_name", "polygon"]),
            _tool("set_tilemap_cells", "Populate cells on a Godot 4.3+ TileMapLayer with in-memory TileSet.", {"node_path": {"type": "string"}, "cells": {"type": "array"}, "tile_size": {"type": "array"}}, ["node_path", "cells"]),
            _tool("create_collision_2d", "Create CollisionShape2D or CollisionPolygon2D under a 2D body.", {"parent_path": {"type": "string"}, "node_name": {"type": "string"}, "shape_type": {"type": "string"}, "size": {"type": "array"}}, ["parent_path", "node_name", "shape_type"]),
            _tool("batch_spawn_nodes_2d", "Batch spawn homogeneous 2D nodes in one serial execution.", {"parent_path": {"type": "string"}, "items": {"type": "array"}}, ["parent_path", "items"]),
        ],
    },
    "materials_shaders": {
        "description": "In-memory StandardMaterial3D, CanvasItemMaterial, parameters, and zero-disk semantic blockout coloring.",
        "tools": [
            _tool("create_material_3d", "Create an in-memory or res:// StandardMaterial3D.", {"node_path": {"type": "string"}, "albedo_color": {"type": "array"}, "roughness": {"type": "number"}}, ["node_path"]),
            _tool("set_material_parameter", "Update a StandardMaterial3D or ShaderMaterial parameter.", {"node_path": {"type": "string"}, "property_name": {"type": "string"}, "value": {}}, ["node_path", "property_name"]),
            _tool("apply_semantic_blockout_colors", "Assign zero-disk-write memory material_override semantic colors.", {"targets": {"type": "array"}, "palette": {"type": "object"}}, ["targets"]),
            _tool("create_canvas_material_2d", "Create a 2D CanvasItemMaterial or ShaderMaterial.", {"node_path": {"type": "string"}, "blend_mode": {"type": "string"}}, ["node_path"]),
        ],
    },
    "resources_fs": {
        "description": "res:// virtual filesystem discovery, safe saving, deletion, and path boundary validation.",
        "tools": [
            _tool("find_resources", "Search resources strictly under res:// by extension or prefix.", {"root_path": {"type": "string"}, "extension": {"type": "string"}}),
            _tool("save_resource", "Save a resource under res:// (blocked while Playtest active).", {"res_path": {"type": "string"}}, ["res_path"]),
            _tool("delete_resources", "Delete resources under res:// (requires approval if >10).", {"resource_paths": {"type": "array", "items": {"type": "string"}}}, ["resource_paths"]),
            _tool("validate_res_path", "Validate that a path stays strictly within res:// and outside harness addon.", {"res_path": {"type": "string"}}, ["res_path"]),
        ],
    },
    "lighting_env_3d": {
        "description": "3D lighting (DirectionalLight3D/OmniLight3D/SpotLight3D), WorldEnvironment, and ProceduralSkyMaterial.",
        "tools": [
            _tool("set_light_3d", "Configure 3D light energy, color, and shadows.", {"node_path": {"type": "string"}, "light_energy": {"type": "number"}, "light_color": {"type": "array"}}, ["node_path"]),
            _tool("update_world_environment", "Configure WorldEnvironment ambient light, fog, and glow.", {"node_path": {"type": "string"}, "ambient_light_energy": {"type": "number"}, "fog_enabled": {"type": "boolean"}}, ["node_path"]),
            _tool("setup_sky_3d", "Configure Sky and ProceduralSkyMaterial in WorldEnvironment.", {"node_path": {"type": "string"}, "sky_top_color": {"type": "array"}, "sky_horizon_color": {"type": "array"}}, ["node_path"]),
        ],
    },
    "lighting_2d": {
        "description": "2D PointLight2D/DirectionalLight2D and CanvasModulate ambient darkness.",
        "tools": [
            _tool("set_light_2d", "Configure PointLight2D energy, color, and texture scale.", {"node_path": {"type": "string"}, "energy": {"type": "number"}, "color": {"type": "array"}}, ["node_path"]),
            _tool("create_canvas_modulate", "Create or update a CanvasModulate node for 2D scene mood.", {"parent_path": {"type": "string"}, "node_name": {"type": "string"}, "color": {"type": "array"}}, ["parent_path", "node_name", "color"]),
        ],
    },
    "physics_navigation": {
        "description": "Godot collision layers/masks, 3D/2D physics raycasts, and NavigationRegion baking.",
        "tools": [
            _tool("set_collision_layer_mask", "Set collision_layer and collision_mask bitmasks on a physics node.", {"node_path": {"type": "string"}, "collision_layer": {"type": "integer"}, "collision_mask": {"type": "integer"}}, ["node_path"]),
            _tool("raycast_3d", "Perform a 3D physics raycast between start and end coordinates.", {"start": {"type": "array"}, "end": {"type": "array"}, "collision_mask": {"type": "integer"}}, ["start", "end"]),
            _tool("raycast_2d", "Perform a 2D physics raycast between start and end coordinates.", {"start": {"type": "array"}, "end": {"type": "array"}, "collision_mask": {"type": "integer"}}, ["start", "end"]),
            _tool("bake_navigation_mesh", "Bake NavigationMesh on a NavigationRegion3D or NavigationRegion2D.", {"node_path": {"type": "string"}, "timeout_s": {"type": "number"}}, ["node_path"]),
        ],
    },
    "gdscript_exec": {
        "description": "Sandboxed GDScript execution, expression evaluation, res:// script writing, and syntax checking.",
        "tools": [
            _tool("execute_gdscript", "Execute validated GDScript on the Godot main thread.", {"code": {"type": "string"}}, ["code"]),
            _tool("eval_gdscript_expr", "Evaluate a read-only GDScript expression.", {"expression": {"type": "string"}}, ["expression"]),
            _tool("write_gdscript", "Write a GDScript file strictly under res:// (outside harness addon).", {"res_path": {"type": "string"}, "content": {"type": "string"}}, ["res_path", "content"]),
            _tool("validate_gdscript_syntax", "Statically validate GDScript safety and syntax without execution.", {"code": {"type": "string"}}, ["code"]),
        ],
    },
    "animation_tween": {
        "description": "AnimationPlayer authoring, property tracks, and playback control.",
        "tools": [
            _tool("create_animation_player", "Create an AnimationPlayer node under parent_path.", {"parent_path": {"type": "string"}, "node_name": {"type": "string"}}, ["parent_path", "node_name"]),
            _tool("add_animation_track", "Add a value track and keyframes to an AnimationPlayer.", {"node_path": {"type": "string"}, "animation_name": {"type": "string"}, "track_path": {"type": "string"}, "keyframes": {"type": "array"}}, ["node_path", "animation_name", "track_path"]),
            _tool("play_animation", "Play or stop a named animation on an AnimationPlayer.", {"node_path": {"type": "string"}, "animation_name": {"type": "string"}}, ["node_path", "animation_name"]),
        ],
    },
    "scene_io": {
        "description": "Scene opening, Playtest-guarded saving, runtime state inspection, and EditorUndoRedo undo/redo.",
        "tools": [
            _tool("open_scene", "Open an existing .tscn scene under res://.", {"scene_path": {"type": "string"}}, ["scene_path"]),
            _tool("save_scene", "Save active or specified .tscn scene (blocked while Playtest active).", {"scene_path": {"type": "string"}}),
            _tool("get_state", "Read EngineRuntimeState (is_playtest_active, open_scene, dirty_scenes).", {}),
            _tool("undo", "Undo the last committed EditorUndoRedoManager action.", {}),
            _tool("redo", "Redo the last undone EditorUndoRedoManager action.", {}),
        ],
    },
    "playtest_control": {
        "description": "Godot Playtest (F5/F6) lifecycle control and runtime query.",
        "tools": [
            _tool("start_playtest", "Start running the active or main scene in Godot Playtest.", {"scene_path": {"type": "string"}}),
            _tool("stop_playtest", "Stop the currently running Godot Playtest session.", {}),
            _tool("query_playtest_state", "Query whether Godot Playtest is currently active.", {}),
        ],
    },
    "visual_qa": {
        "description": "Viewport PNG capture, 360-degree orbit turntable GIF89a, and frame luminance QA inspection.",
        "tools": [
            _tool("capture_viewport_png", "Capture non-blocking SubViewport PNG screenshot.", {"dimension": {"type": "string"}, "camera_pose": {"type": "object"}, "width": {"type": "integer"}, "height": {"type": "integer"}}),
            _tool("capture_orbit_turntable", "Capture 360-degree orbit GIF89a turntable and 2x2 overview.", {"bounds_m": {"type": "object"}, "frames": {"type": "integer"}, "timeout_s": {"type": "number"}}),
            _tool("inspect_frame_luma", "Verify PNG/GIF magic bytes, resolution, luma_mean > 2.0, luma_std > 1.0.", {"image_path": {"type": "string"}}, ["image_path"]),
        ],
    },
    "bidirectional_sync": {
        "description": "Godot <-> Studio bidirectional metadata probe, structured diff, and merge/replace apply.",
        "tools": [
            _tool("probe_godot_scene", "Probe harness_* metadata and collapsed untagged nodes from Godot scene.", {"prefix": {"type": "string"}, "include_untagged": {"type": "boolean"}, "max_nodes": {"type": "integer"}}, ["prefix"]),
            _tool("compute_sync_diff", "Compute added/modified/deleted/unchanged diff between Studio and Godot.", {"prefix": {"type": "string"}, "mode": {"type": "string"}, "sketch": {"type": "object"}}, ["prefix", "mode", "sketch"]),
            _tool("apply_sync_merge", "Apply selected diff items into Studio sketch respecting harness_lock.", {"sketch": {"type": "object"}, "diff_items": {"type": "array"}, "selected_ids": {"type": "array"}, "merge_mode": {"type": "string"}}, ["sketch", "diff_items", "selected_ids"]),
        ],
    },
    "project_validation": {
        "description": "Headless Godot verification, Godot 4.x scene convention auditing, and automated test runner.",
        "tools": [
            _tool("run_godot_headless_check", "Run Godot --headless --quit validation check on project.", {"scene_path": {"type": "string"}, "timeout_s": {"type": "number"}}),
            _tool("audit_scene_conventions", "Audit scene for deprecated Godot 3 APIs, scale zeros, and naming rules.", {"scene_path": {"type": "string"}}),
            _tool("run_godot_tests", "Execute Godot scene/script test suite with timeout floor >= 120s.", {"test_suite": {"type": "string"}, "timeout_s": {"type": "number"}}),
        ],
    },
    "diagnostics_logs": {
        "description": "Editor log ring inspection and GDScript static/runtime diagnostics.",
        "tools": [
            _tool("query_editor_logs", "Query recent Godot editor/plugin log entries by severity.", {"severity": {"type": "string"}, "limit": {"type": "integer"}}),
            _tool("get_script_diagnostics", "Retrieve structured GDScript syntax and runtime diagnostics.", {"res_path": {"type": "string"}}),
        ],
    },
    "bridge_control": {
        "description": "127.0.0.1 loopback bridge health probe and Godot capability discovery.",
        "tools": [
            _tool("probe_endpoint", "Probe 127.0.0.1 loopback endpoint health.", {"endpoint": {"type": "string"}}, ["endpoint"]),
            _tool("get_godot_capabilities", "Inspect connected Godot version, renderer, and bridge capabilities.", {}),
        ],
    },
}


def estimate_schema_tokens(tools: list[dict[str, Any]]) -> int:
    """按 SPEC §3.1 公式 `ceil(len(json.dumps(tools, sort_keys=True)) / 4)` 估算 Schema Token 数。"""
    serialized = json.dumps(tools, sort_keys=True, ensure_ascii=False)
    return math.ceil(len(serialized) / 4)


def compute_token_compression_stats(
    host: ToolSearchHost | None = None,
) -> dict[str, Any]:
    """统计 4 元工具相比 58 工具扁平 Schema 的 Token 压缩率。"""
    meta_tools = [dict(t) for t in META_TOOLS]
    if host is not None:
        flat_tools = []
        for ts_name, ts_info in CANONICAL_TOOLSETS.items():
            for tool_def in ts_info["tools"]:
                flat_tools.append(
                    {
                        "name": tool_def["name"],
                        "description": f"[{ts_name}] {tool_def['description']}",
                        "inputSchema": dict(tool_def["inputSchema"]),
                        "toolset": ts_name,
                    }
                )
    else:
        flat_tools = [
            {
                "name": tool_def["name"],
                "description": f"[{ts_name}] {tool_def['description']}",
                "inputSchema": dict(tool_def["inputSchema"]),
                "toolset": ts_name,
            }
            for ts_name, ts_info in CANONICAL_TOOLSETS.items()
            for tool_def in ts_info["tools"]
        ]

    meta_tokens = estimate_schema_tokens(meta_tools)
    flat_tokens = estimate_schema_tokens(flat_tools)
    saved_tokens = max(0, flat_tokens - meta_tokens)
    savings_ratio = (saved_tokens / flat_tokens) if flat_tokens > 0 else 0.0
    return {
        "meta_tool_count": len(meta_tools),
        "flat_tool_count": len(flat_tools),
        "toolset_count": len(CANONICAL_TOOLSETS),
        "meta_tokens": meta_tokens,
        "flat_tokens": flat_tokens,
        "saved_tokens": saved_tokens,
        "savings_ratio": round(savings_ratio, 6),
        "savings_percent": round(savings_ratio * 100.0, 2),
    }


def _build_canonical_tool_schemas() -> dict[str, dict[str, Any]]:
    schemas: dict[str, dict[str, Any]] = {}
    for ts_info in CANONICAL_TOOLSETS.values():
        for tool_def in ts_info["tools"]:
            schemas[tool_def["name"]] = dict(tool_def["inputSchema"])
    return schemas


def _to_plain_dict(obj: Any) -> Any:
    if obj is None:
        return None
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return {k: _to_plain_dict(v) for k, v in dataclasses.asdict(obj).items()}
    if isinstance(obj, dict):
        return {k: _to_plain_dict(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_to_plain_dict(v) for v in obj]
    return obj


_SNAPSHOT_PAIR_KEYS: tuple[tuple[str, str], ...] = (
    ("before", "after"),
    ("before_snapshot", "after_snapshot"),
    ("baseline_snapshot", "readback_snapshot"),
)


def _has_dict_snapshot_pair(payload: Any) -> bool:
    """判定负载字典是否已包含成对的字典型前后快照。"""
    if not isinstance(payload, dict):
        return False
    return any(
        bk in payload
        and ak in payload
        and isinstance(payload[bk], dict)
        and isinstance(payload[ak], dict)
        for bk, ak in _SNAPSHOT_PAIR_KEYS
    )


def _compact_call_tool_payloads(
    data_payload: Any,
    verif_payload: Any,
    *,
    level: ReadbackLevel,
    fallback_property: str = "",
) -> tuple[Any, Any]:
    """对 call_tool 实际执行的工具响应负载应用写后回读压缩（兼容整树字典快照与单属性回读）。"""
    if level == "full":
        return data_payload, verif_payload

    norm_data = data_payload
    norm_verif = verif_payload

    if (
        level == "diff"
        and not _has_dict_snapshot_pair(data_payload)
        and not _has_dict_snapshot_pair(verif_payload)
    ):
        prop_name = ""
        if isinstance(verif_payload, dict) and isinstance(
            verif_payload.get("property_name"), str
        ):
            prop_name = verif_payload["property_name"].strip()
        if (
            not prop_name
            and isinstance(data_payload, dict)
            and isinstance(data_payload.get("property_name"), str)
        ):
            prop_name = data_payload["property_name"].strip()
        if not prop_name:
            prop_name = fallback_property.strip()
        prop_key = prop_name or "value"

        if (
            isinstance(data_payload, dict)
            and "before" in data_payload
            and "after" in data_payload
        ):
            norm_data = dict(data_payload)
            norm_data["before"] = {prop_key: data_payload["before"]}
            norm_data["after"] = {prop_key: data_payload["after"]}
        elif (
            isinstance(verif_payload, dict)
            and "before" in verif_payload
            and "after" in verif_payload
        ):
            norm_verif = dict(verif_payload)
            norm_verif["before"] = {prop_key: verif_payload["before"]}
            norm_verif["after"] = {prop_key: verif_payload["after"]}

    return compact_tool_response(norm_data, norm_verif, level=level)


def _validate_batch_count(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(
            f"'batch_count' must be a non-boolean integer >= 1, got {value!r}."
        )
    return value


class ToolSearchHost:
    """
    Godot 4.x MCP Tool Search Host：
    - `bEnableToolSearch=True` 时 `tools/list` 仅暴露 4 个元工具；
    - `bEnableToolSearch=False` 时扁平展开 16 个工具集 / 58 工具供消融对比；
    - 严禁向 MCP 暴露 `HIDDEN_SYSTEM_TOOLS` 或 `/api/system-tools/`。
    """

    def __init__(
        self,
        orchestrator: HarnessOrchestrator | None = None,
        *,
        adapter: Any | None = None,
        enable_tool_search: bool = True,
        bEnableToolSearch: bool | None = None,
        tool_search_enabled: bool | None = None,
        config: HarnessConfig | None = None,
        compact_readback: bool = False,
        readback_level: ReadbackLevel | None = None,
    ) -> None:
        if bEnableToolSearch is not None:
            resolved_flag = bool(bEnableToolSearch)
        elif tool_search_enabled is not None:
            resolved_flag = bool(tool_search_enabled)
        else:
            resolved_flag = bool(enable_tool_search)

        default_level: ReadbackLevel = (
            "compact" if bool(compact_readback) else "full"
        )
        effective_level = parse_readback_level(readback_level, default=default_level)

        self.enable_tool_search = resolved_flag
        self.bEnableToolSearch = resolved_flag
        self.readback_level: ReadbackLevel = effective_level
        self.compact_readback: bool = effective_level != "full"
        self._compact_readback: bool = self.compact_readback

        if orchestrator is not None:
            self.orchestrator = orchestrator
        elif adapter is not None:
            resolved_config = config or HarnessConfig()
            schema_validator = (
                SchemaValidator(
                    tool_schemas=_build_canonical_tool_schemas(),
                    strict_registry=True,
                )
                if resolved_config.strict_tool_registry
                else None
            )
            self.orchestrator = HarnessOrchestrator(
                adapter=adapter,
                config=resolved_config,
                schema_validator=schema_validator,
                tx_middleware=TransactionMiddleware(adapter),
            )
        else:
            raise ValueError(
                "ToolSearchHost requires either 'orchestrator' or 'adapter'."
            )

        self._call_counter = 0
        self._tool_to_toolset: dict[str, tuple[str, dict[str, Any]]] = {}
        for ts_name, ts_info in CANONICAL_TOOLSETS.items():
            for tool_def in ts_info["tools"]:
                t_name = tool_def["name"]
                if t_name in HIDDEN_SYSTEM_TOOLS:
                    raise ValueError(
                        f"Hidden system tool {t_name!r} must not appear in MCP catalog."
                    )
                self._tool_to_toolset[t_name] = (ts_name, tool_def)

    def _visible_tool_names(self) -> list[str]:
        """返回对模型可见的规范工具名称列表（与 describe_tools 可见范围一致，排除隐藏系统工具）。"""
        return [
            t_name
            for t_name in self._tool_to_toolset
            if not _is_hidden_system_tool_ref(t_name)
        ]

    def list_tools(self) -> list[dict[str, Any]]:
        """返回符合 MCP tools/list 格式的规范化工具列表。"""
        if self.enable_tool_search:
            return [dict(t) for t in META_TOOLS]

        flat: list[dict[str, Any]] = []
        for ts_name, ts_info in CANONICAL_TOOLSETS.items():
            for tool_def in ts_info["tools"]:
                t_name = tool_def["name"]
                if t_name in HIDDEN_SYSTEM_TOOLS:
                    continue
                flat.append(
                    {
                        "name": t_name,
                        "description": f"[{ts_name}] {tool_def['description']}",
                        "inputSchema": dict(tool_def["inputSchema"]),
                        "toolset": ts_name,
                    }
                )
        return flat

    def tools_list(self) -> dict[str, Any]:
        """返回 `{"tools": [...]}` 信封格式。"""
        return {"tools": self.list_tools()}

    def get_token_compression_stats(self) -> dict[str, Any]:
        """返回 4 元工具 vs 58 工具扁平列表的 Schema Token 压缩统计。"""
        return compute_token_compression_stats(self)

    def list_toolsets(self) -> dict[str, Any]:
        """元工具 1：返回 16 个语义工具集紧凑索引。"""
        toolsets_summary = [
            {
                "name": ts_name,
                "description": ts_info["description"],
                "tool_count": len(ts_info["tools"]),
            }
            for ts_name, ts_info in CANONICAL_TOOLSETS.items()
        ]
        return {
            "success": True,
            "ok": True,
            "toolsets": toolsets_summary,
            "count": len(toolsets_summary),
        }

    def describe_toolsets(
        self, toolsets: list[str] | tuple[str, ...] | str
    ) -> dict[str, Any]:
        """元工具 2：仅返回请求工具集的工具名与单句简介。"""
        if isinstance(toolsets, str):
            requested = [toolsets]
        elif isinstance(toolsets, (list, tuple)) and all(
            isinstance(ts, str) for ts in toolsets
        ):
            requested = list(toolsets)
        else:
            return {
                "success": False,
                "ok": False,
                "error": {
                    "code": "INVALID_PARAMS",
                    "message": "'toolsets' must be a string or a list/tuple of strings.",
                },
                "toolsets": {},
                "tools": [],
            }
        if not requested:
            return {
                "success": False,
                "ok": False,
                "error": {
                    "code": "INVALID_PARAMS",
                    "message": "No toolsets specified.",
                },
                "toolsets": {},
                "tools": [],
            }

        unknown = [ts for ts in requested if ts not in CANONICAL_TOOLSETS]
        if unknown:
            return {
                "success": False,
                "ok": False,
                "error": f"Unknown toolset(s): {', '.join(unknown)}",
                "unknown": unknown,
                "toolsets": {},
                "tools": [],
            }

        described_sets: dict[str, Any] = {}
        tools_out: list[dict[str, Any]] = []
        for ts_name in requested:
            ts_info = CANONICAL_TOOLSETS[ts_name]
            ts_tools = [
                {
                    "name": t["name"],
                    "toolset": ts_name,
                    "description": t["description"],
                }
                for t in ts_info["tools"]
            ]
            described_sets[ts_name] = {
                "name": ts_name,
                "description": ts_info["description"],
                "tools": ts_tools,
            }
            tools_out.extend(ts_tools)

        return {
            "success": True,
            "ok": True,
            "toolsets": described_sets,
            "tools": tools_out,
        }

    def describe_tools(
        self, tools: list[str] | tuple[str, ...] | str
    ) -> dict[str, Any]:
        """元工具 3：返回指定工具的完整 JSON inputSchema（严禁泄露隐藏系统工具）。"""
        if isinstance(tools, str):
            requested = [tools]
        elif isinstance(tools, (list, tuple)) and all(
            isinstance(t, str) for t in tools
        ):
            requested = list(tools)
        else:
            return {
                "success": False,
                "ok": False,
                "error": {
                    "code": "INVALID_PARAMS",
                    "message": "'tools' must be a string or a list/tuple of strings.",
                },
                "tools": [],
            }
        if not requested:
            return {
                "success": False,
                "ok": False,
                "error": {
                    "code": "INVALID_PARAMS",
                    "message": "No tools specified.",
                },
                "tools": [],
            }

        unknown: list[str] = []
        described: list[dict[str, Any]] = []
        for name in requested:
            if _is_hidden_system_tool_ref(name):
                unknown.append(name)
                continue
            entry = self._tool_to_toolset.get(name)
            if entry is None:
                unknown.append(name)
                continue
            ts_name, tool_def = entry
            described.append(
                {
                    "name": tool_def["name"],
                    "toolset": ts_name,
                    "description": tool_def["description"],
                    "inputSchema": dict(tool_def["inputSchema"]),
                }
            )

        if unknown:
            return {
                "success": False,
                "ok": False,
                "error": f"Unknown tool(s): {', '.join(unknown)}",
                "unknown": unknown,
                "tools": described,
            }

        return {
            "success": True,
            "ok": True,
            "tools": described,
        }

    def call_tool(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
        toolset: str | None = None,
        *,
        batch_count: int = 1,
        is_homogeneous: bool = False,
        approval_token: str | None = None,
    ) -> dict[str, Any]:
        """元工具 4：拦截隐藏系统工具与未知无归属工具，经由五层编排器执行。"""
        if not isinstance(name, str) or not name.strip():
            return {
                "success": False,
                "ok": False,
                "error": {
                    "code": "INVALID_TOOL_NAME",
                    "message": "Tool name must be a non-empty string.",
                },
            }

        try:
            validated_batch_count = _validate_batch_count(batch_count)
        except ValueError as exc:
            return {
                "success": False,
                "ok": False,
                "error": {
                    "code": "INVALID_PARAMS",
                    "message": str(exc),
                },
            }

        if not isinstance(is_homogeneous, bool):
            return {
                "success": False,
                "ok": False,
                "error": {
                    "code": "INVALID_PARAMS",
                    "message": f"'is_homogeneous' must be a boolean, got {is_homogeneous!r}.",
                },
            }

        if arguments is not None and not isinstance(arguments, dict):
            return {
                "success": False,
                "ok": False,
                "error": {
                    "code": "INVALID_PARAMS",
                    "message": f"'arguments' must be a JSON object or null, got {type(arguments).__name__}.",
                },
            }

        if toolset is not None and not isinstance(toolset, str):
            return {
                "success": False,
                "ok": False,
                "error": {
                    "code": "INVALID_PARAMS",
                    "message": f"'toolset' must be a string or null, got {type(toolset).__name__}.",
                },
            }

        clean_name = name.strip()
        norm_name = clean_name.lower()
        if _is_hidden_system_tool_ref(clean_name):
            return {
                "success": False,
                "ok": False,
                "tool_name": clean_name,
                "error": {
                    "code": "HIDDEN_SYSTEM_TOOL_FORBIDDEN",
                    "message": f"Hidden system tool '{clean_name}' is isolated to /api/system-tools/ and forbidden over MCP.",
                },
            }

        clean_toolset = toolset.strip() if isinstance(toolset, str) else None
        catalog_entry = self._tool_to_toolset.get(clean_name) or self._tool_to_toolset.get(
            norm_name
        )
        if catalog_entry is not None:
            resolved_toolset = clean_toolset or catalog_entry[0]
            canonical_name = catalog_entry[1]["name"]
        elif (
            clean_toolset in CANONICAL_TOOLSETS
            and not self.orchestrator.config.strict_tool_registry
        ):
            resolved_toolset = clean_toolset
            canonical_name = norm_name
        else:
            return {
                "success": False,
                "ok": False,
                "tool_name": clean_name,
                "error": with_hint(
                    {
                        "code": "UNKNOWN_TOOL",
                        "message": f"Unknown MCP tool '{clean_name}'.",
                    },
                    did_you_mean=suggest_tool_names(
                        clean_name,
                        self._visible_tool_names(),
                    ),
                ),
            }

        self._call_counter += 1
        args_dict = dict(arguments) if isinstance(arguments, dict) else {}
        req = ToolCallRequest(
            call_id=f"mcp-{self._call_counter:04d}",
            tool_name=canonical_name,
            toolset=resolved_toolset,
            arguments=args_dict,
            batch_count=validated_batch_count,
            is_homogeneous=is_homogeneous,
            caller_step=self._call_counter - 1,
            approval_token=approval_token,
        )
        resp = self.orchestrator.handle_tool_call(req)
        data_payload = _to_plain_dict(resp.data)
        verif_payload = _to_plain_dict(resp.verification)
        error_payload = _to_plain_dict(resp.error)
        if (
            not resp.success
            and isinstance(error_payload, dict)
            and error_payload.get("code") in _ARG_VALIDATION_ERROR_CODES
            and catalog_entry is not None
        ):
            canonical_schema = catalog_entry[1].get("inputSchema")
            if isinstance(canonical_schema, dict):
                error_payload = with_hint(
                    error_payload,
                    expected_schema=canonical_schema,
                )
        if self.readback_level != "full":
            # L4 事务回读与静默空操作拦截仍 100% 完整执行，仅对 call_tool 业务执行返回体按档位裁剪快照或提取叶子变化
            data_payload, verif_payload = _compact_call_tool_payloads(
                data_payload,
                verif_payload,
                level=self.readback_level,
                fallback_property=str(
                    args_dict.get("property_name") or args_dict.get("property") or ""
                ).strip(),
            )
        return {
            "success": resp.success,
            "ok": resp.success,
            "call_id": resp.call_id,
            "tool_name": canonical_name,
            "toolset": resolved_toolset,
            "risk_tier": resp.risk_tier.value if resp.risk_tier is not None else None,
            "data": data_payload,
            "advisories": list(resp.advisories),
            "verification": verif_payload,
            "error": error_payload,
            "step_index": resp.step_index,
            "duration_ms": resp.duration_ms,
            "effective_timeout_s": resp.effective_timeout_s,
        }

    def call_meta_tool(
        self, name: str, arguments: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """分发 MCP 元工具调用（list_toolsets / describe_toolsets / describe_tools / call_tool）。"""
        if arguments is not None and not isinstance(arguments, dict):
            return {
                "success": False,
                "ok": False,
                "error": {
                    "code": "INVALID_PARAMS",
                    "message": "'arguments' must be a JSON object.",
                },
            }
        args = dict(arguments) if isinstance(arguments, dict) else {}
        if name == "list_toolsets":
            return self.list_toolsets()
        if name == "describe_toolsets":
            return self.describe_toolsets(args.get("toolsets", []))
        if name == "describe_tools":
            return self.describe_tools(args.get("tools", []))
        if name == "call_tool":
            raw_name = args.get("name", "")
            if not isinstance(raw_name, str):
                return {
                    "success": False,
                    "ok": False,
                    "error": {
                        "code": "INVALID_PARAMS",
                        "message": f"'name' must be a string, got {raw_name!r}.",
                    },
                }
            raw_batch = args["batch_count"] if "batch_count" in args else 1
            try:
                validated_batch = _validate_batch_count(raw_batch)
            except ValueError as exc:
                return {
                    "success": False,
                    "ok": False,
                    "error": {
                        "code": "INVALID_PARAMS",
                        "message": str(exc),
                    },
                }
            raw_homo = args["is_homogeneous"] if "is_homogeneous" in args else False
            if not isinstance(raw_homo, bool):
                return {
                    "success": False,
                    "ok": False,
                    "error": {
                        "code": "INVALID_PARAMS",
                        "message": f"'is_homogeneous' must be a boolean, got {raw_homo!r}.",
                    },
                }
            raw_tool_args = args.get("arguments")
            if raw_tool_args is not None and not isinstance(raw_tool_args, dict):
                return {
                    "success": False,
                    "ok": False,
                    "error": {
                        "code": "INVALID_PARAMS",
                        "message": f"'arguments' must be a JSON object or null, got {type(raw_tool_args).__name__}.",
                    },
                }
            raw_toolset = args.get("toolset")
            if raw_toolset is not None and not isinstance(raw_toolset, str):
                return {
                    "success": False,
                    "ok": False,
                    "error": {
                        "code": "INVALID_PARAMS",
                        "message": f"'toolset' must be a string or null, got {type(raw_toolset).__name__}.",
                    },
                }
            return self.call_tool(
                name=raw_name,
                arguments=raw_tool_args,
                toolset=raw_toolset,
                batch_count=validated_batch,
                is_homogeneous=raw_homo,
                approval_token=args.get("approval_token"),
            )
        if (
            name in self._tool_to_toolset
            or name.strip().lower() in self._tool_to_toolset
            or _is_hidden_system_tool_ref(name)
        ):
            return self.call_tool(name=name, arguments=args)
        return {
            "success": False,
            "ok": False,
            "error": {
                "code": "UNKNOWN_META_TOOL",
                "message": f"Unknown meta-tool '{name}'.",
            },
        }

    def handle_request(self, rpc_payload: dict[str, Any]) -> dict[str, Any]:
        """处理标准 JSON-RPC 2.0 请求并返回 `{"jsonrpc": "2.0", "id": ..., "result": ...}`。"""
        if not isinstance(rpc_payload, dict):
            return {
                "jsonrpc": "2.0",
                "id": None,
                "error": {
                    "code": -32600,
                    "message": "Invalid Request: payload must be a JSON object.",
                },
            }
        rpc_id = rpc_payload.get("id")
        method = rpc_payload.get("method", "")
        raw_params = rpc_payload.get("params")
        params = {} if raw_params is None else raw_params

        if method == "initialize":
            result: Any = {
                "protocolVersion": "2025-11-25",
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "GodotAgentHarnessMCP", "version": "0.1.0"},
            }
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = self.tools_list()
        elif method == "tools/call":
            if not isinstance(params, dict):
                return {
                    "jsonrpc": "2.0",
                    "id": rpc_id,
                    "error": {
                        "code": -32602,
                        "message": "Invalid params: 'params' must be an object.",
                    },
                }
            tool_name = params.get("name", "")
            if not isinstance(tool_name, str) or not tool_name.strip():
                return {
                    "jsonrpc": "2.0",
                    "id": rpc_id,
                    "error": {
                        "code": -32602,
                        "message": "Invalid params: 'name' must be a non-empty string.",
                    },
                }
            tool_args = params.get("arguments")
            if tool_args is None:
                tool_args = {}
            elif not isinstance(tool_args, dict):
                return {
                    "jsonrpc": "2.0",
                    "id": rpc_id,
                    "error": {
                        "code": -32602,
                        "message": "Invalid params: 'arguments' must be an object.",
                    },
                }
            try:
                result = self.call_meta_tool(tool_name, tool_args)
            except (ValueError, TypeError) as exc:
                return {
                    "jsonrpc": "2.0",
                    "id": rpc_id,
                    "error": {"code": -32602, "message": str(exc)},
                }
            if (
                isinstance(result, dict)
                and result.get("success") is False
                and isinstance(result.get("error"), dict)
                and result["error"].get("code") == "INVALID_PARAMS"
            ):
                return {
                    "jsonrpc": "2.0",
                    "id": rpc_id,
                    "error": {
                        "code": -32602,
                        "message": str(
                            result["error"].get("message") or "Invalid params"
                        ),
                    },
                }
        else:
            return {
                "jsonrpc": "2.0",
                "id": rpc_id,
                "error": {"code": -32601, "message": f"Method not found: {method}"},
            }

        return {"jsonrpc": "2.0", "id": rpc_id, "result": result}


MCPHost = ToolSearchHost
MCPToolSearchHost = ToolSearchHost
ToolSearchServer = ToolSearchHost
ToolSearchRegistry = ToolSearchHost
