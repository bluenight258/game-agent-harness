"""UE5.8 MCP Tool Search Host（4 个元工具 + 16 个语义子系统 + 消融对比 + 系统通道隔离）。"""

from __future__ import annotations

import dataclasses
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
from ue_harness.adapters.base import UEEngineAdapter
from ue_harness.config import HarnessConfig
from ue_harness.gateway.orchestrator import HarnessOrchestrator
from ue_harness.gateway.schema_validator import SchemaValidator
from ue_harness.models import ToolCallRequest
from ue_harness.transactions.tx_middleware import TransactionMiddleware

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
        "description": "List available UE5 semantic toolsets (compact index).",
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "describe_toolsets",
        "description": "Describe tools belonging to one or more named UE5 toolsets.",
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
        "description": "Return full JSON inputSchema for requested UE5 tools.",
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
        "description": "Invoke a UE5 tool through the 5-layer Harness orchestrator.",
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


def _tool(name: str, description: str, properties: dict[str, Any] | None = None, required: list[str] | None = None) -> dict[str, Any]:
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
    "level_actors": {
        "description": "Level actor spawning, transforms, and property editing via EditorActorSubsystem.",
        "tools": [
            _tool("spawn_actor", "Spawn an actor in the active level.", {"actor_path": {"type": "string"}, "location": {"type": "array"}}, ["actor_path"]),
            _tool("set_actor_location", "Move an actor to a target Z-up world location.", {"actor_path": {"type": "string"}, "location": {"type": "array"}}, ["actor_path", "location"]),
            _tool("set_actor_rotation", "Set actor rotation (pitch, yaw, roll).", {"actor_path": {"type": "string"}, "rotation": {"type": "array"}}, ["actor_path", "rotation"]),
            _tool("set_actor_scale", "Set actor 3D scale.", {"actor_path": {"type": "string"}, "scale": {"type": "array"}}, ["actor_path", "scale"]),
            _tool("set_actor_property", "Transactionally update an actor property with readback.", {"object_path": {"type": "string"}, "property_name": {"type": "string"}, "value": {}}, ["object_path", "property_name"]),
            _tool("batch_spawn_static_meshes", "Batch spawn static mesh actors in a single execution.", {"actor_path": {"type": "string"}, "count": {"type": "integer"}}),
            _tool("get_scene_info", "Inspect active level actors and scene metadata.", {"level": {"type": "string"}}),
        ],
    },
    "blueprint_graph": {
        "description": "Blueprint creation, node graph inspection, serialization, and compilation.",
        "tools": [
            _tool("create_blueprint", "Create a new Blueprint asset.", {"asset_path": {"type": "string"}, "parent_class": {"type": "string"}}, ["asset_path"]),
            _tool("add_blueprint_node", "Add a K2Node to a Blueprint graph.", {"asset_path": {"type": "string"}, "node_type": {"type": "string"}}, ["asset_path", "node_type"]),
            _tool("compile_blueprint", "Compile a Blueprint asset and collect diagnostics.", {"asset_path": {"type": "string"}}, ["asset_path"]),
            _tool("serialize_blueprint", "Serialize Blueprint graph at Minimal/Standard/Extended/Complete depth.", {"asset_path": {"type": "string"}, "depth": {"type": "string"}, "max_nodes": {"type": "integer"}}, ["asset_path"]),
        ],
    },
    "material_graph": {
        "description": "Material creation, parameter tuning, and shader recompilation.",
        "tools": [
            _tool("create_material", "Create a Material or MaterialInstance asset.", {"asset_path": {"type": "string"}}, ["asset_path"]),
            _tool("set_material_parameter", "Update scalar/vector material parameter.", {"object_path": {"type": "string"}, "property_name": {"type": "string"}, "value": {}}, ["object_path", "property_name"]),
            _tool("recompile_material", "Trigger material shader recompilation.", {"asset_path": {"type": "string"}}, ["asset_path"]),
        ],
    },
    "asset_registry": {
        "description": "Content Browser asset discovery, saving, deletion, and redirector fixup.",
        "tools": [
            _tool("find_assets", "Query Unreal AssetRegistry by path or class.", {"package_path": {"type": "string"}, "class_name": {"type": "string"}}),
            _tool("save_assets", "Save dirty asset packages to disk.", {"asset_paths": {"type": "array", "items": {"type": "string"}}}, ["asset_paths"]),
            _tool("delete_assets", "Delete asset packages (requires approval if >10).", {"asset_paths": {"type": "array", "items": {"type": "string"}}}, ["asset_paths"]),
            _tool("fix_up_redirectors", "Fix up object redirectors (requires approval if >10).", {"asset_paths": {"type": "array", "items": {"type": "string"}}}),
        ],
    },
    "sequencer": {
        "description": "Level Sequence authoring, tracks, and playback control.",
        "tools": [
            _tool("create_level_sequence", "Create a LevelSequence asset.", {"asset_path": {"type": "string"}}, ["asset_path"]),
            _tool("add_sequence_track", "Bind an actor/property track to a sequence.", {"sequence_path": {"type": "string"}, "actor_path": {"type": "string"}}, ["sequence_path", "actor_path"]),
            _tool("play_sequence", "Evaluate or play a LevelSequence.", {"sequence_path": {"type": "string"}}, ["sequence_path"]),
        ],
    },
    "lighting_env": {
        "description": "Lighting, sky atmosphere, and reflection capture configuration.",
        "tools": [
            _tool("set_light_intensity", "Adjust light component intensity.", {"object_path": {"type": "string"}, "value": {"type": "number"}}, ["object_path", "value"]),
            _tool("update_sky_atmosphere", "Adjust sky atmosphere parameters.", {"object_path": {"type": "string"}, "params": {"type": "object"}}),
            _tool("rebuild_reflection_captures", "Recapture scene reflection probes.", {}),
        ],
    },
    "physics_collision": {
        "description": "Actor collision presets, rigid-body physics flags, and scene traces.",
        "tools": [
            _tool("set_collision_profile", "Assign collision preset on primitive component.", {"object_path": {"type": "string"}, "profile": {"type": "string"}}),
            _tool("set_simulate_physics", "Toggle physics simulation on primitive component.", {"object_path": {"type": "string"}, "enabled": {"type": "boolean"}}),
            _tool("raycast_scene", "Perform single line trace in world coordinates.", {"start": {"type": "array"}, "end": {"type": "array"}}),
        ],
    },
    "source_control": {
        "description": "Perforce / Source Control status query and OFPA checkout.",
        "tools": [
            _tool("query_source_control", "Query checkout and lock status for assets/OFPA files.", {"paths": {"type": "array", "items": {"type": "string"}}}, ["paths"]),
            _tool("checkout_or_add", "Check out existing or mark-for-add new asset packages.", {"paths": {"type": "array", "items": {"type": "string"}}}, ["paths"]),
        ],
    },
    "cpp_build": {
        "description": "Project /Source/ C++ editing, Live Coding, and UBT build triggers.",
        "tools": [
            _tool("write_source_file", "Write a C++/header file strictly under /Source/.", {"file_path": {"type": "string"}, "content": {"type": "string"}}, ["file_path", "content"]),
            _tool("edit_source_file", "Edit an existing C++/header file strictly under /Source/.", {"file_path": {"type": "string"}, "content": {"type": "string"}}, ["file_path", "content"]),
            _tool("compile_live_coding", "Trigger UE Live Coding hot reload.", {"timeout_s": {"type": "number"}}),
            _tool("ubt_build", "Run UnrealBuildTool build for target.", {"target": {"type": "string"}, "timeout_s": {"type": "number"}}),
        ],
    },
    "data_validation": {
        "description": "L2 DataValidation commandlet and asset convention auditing.",
        "tools": [
            _tool("run_data_validation", "Run UE5 DataValidation -ProjectOnly.", {"timeout_s": {"type": "number"}}),
            _tool("audit_asset_naming", "Audit asset naming prefixes under /Game/.", {"root_path": {"type": "string"}}),
        ],
    },
    "automation_tests": {
        "description": "L3 Automation RunTests execution and report inspection.",
        "tools": [
            _tool("run_automation_tests", "Execute UE5 Automation RunTests with fresh report export.", {"test_prefix": {"type": "string"}, "timeout_s": {"type": "number"}}, ["test_prefix"]),
            _tool("inspect_test_report", "Inspect exported Automation index.json report.", {"report_path": {"type": "string"}}, ["report_path"]),
        ],
    },
    "visual_capture": {
        "description": "L4 -RenderOffScreen pre-tick high-res screenshot capture.",
        "tools": [
            _tool("capture_screenshot", "Capture tick-synced viewport screenshot via -RenderOffScreen.", {"output_path": {"type": "string"}}, ["output_path"]),
            _tool("inspect_frame_diff", "Compute structural image diff metadata between captures.", {"baseline": {"type": "string"}, "candidate": {"type": "string"}}),
        ],
    },
    "python_exec": {
        "description": "In-editor Python execution on Game Thread (EditorLevelLibrary banned).",
        "tools": [
            _tool("execute_python", "Execute UE Python script on Game Thread.", {"code": {"type": "string"}}, ["code"]),
            _tool("eval_python_expr", "Evaluate read-only Python expression in UE.", {"expression": {"type": "string"}}, ["expression"]),
        ],
    },
    "remote_control": {
        "description": "127.0.0.1 Web Remote Control and MCP endpoint inspection.",
        "tools": [
            _tool("probe_endpoint", "Probe 127.0.0.1 loopback endpoint health.", {"endpoint": {"type": "string"}}, ["endpoint"]),
            _tool("remote_get_property", "Read UObject property over Remote Control.", {"object_path": {"type": "string"}, "property_name": {"type": "string"}}, ["object_path", "property_name"]),
        ],
    },
    "editor_state": {
        "description": "Editor state inspection, PIE lifecycle, undo, and level saving.",
        "tools": [
            _tool("get_state", "Read EngineRuntimeState (PIE, open_level, dirty_packages).", {}),
            _tool("save_current_level", "Save current active level (blocked while PIE active).", {}),
            _tool("start_pie", "Start Play-In-Editor session.", {"pie_instance_index": {"type": "integer"}}),
            _tool("stop_pie", "Stop active Play-In-Editor session.", {}),
            _tool("undo", "Undo last committed editor transaction.", {}),
        ],
    },
    "diagnostics_logs": {
        "description": "Editor diagnostic logs, compile errors, and crash context inspection.",
        "tools": [
            _tool("query_editor_logs", "Filter captured editor log entries by severity.", {"severity": {"type": "string"}, "limit": {"type": "integer"}}),
            _tool("get_compile_diagnostics", "Retrieve structured C++/Blueprint compile diagnostics.", {}),
        ],
    },
}


def _build_canonical_tool_schemas() -> dict[str, dict[str, Any]]:
    """构造与 CANONICAL_TOOLSETS 对齐的 SchemaValidator 注册表（兼容 actor_path/object_path 等别名）。"""
    path_alias_tools = {
        "spawn_actor",
        "set_actor_location",
        "set_actor_rotation",
        "set_actor_scale",
        "set_actor_property",
        "set_material_parameter",
        "set_light_intensity",
    }
    value_alias_map = {
        "set_actor_location": ("location", "value", "expected_value"),
        "set_actor_rotation": ("rotation", "value", "expected_value"),
        "set_actor_scale": ("scale", "value", "expected_value"),
        "set_light_intensity": ("value", "expected_value"),
    }
    schemas: dict[str, dict[str, Any]] = {}
    vector_props = ("location", "rotation", "scale", "start", "end")
    for ts_info in CANONICAL_TOOLSETS.values():
        for tool_def in ts_info["tools"]:
            t_name = tool_def["name"]
            base_schema = dict(tool_def["inputSchema"])
            props = {
                k: (dict(v) if isinstance(v, dict) else v)
                for k, v in (base_schema.get("properties") or {}).items()
            }
            for vp in vector_props:
                if vp in props:
                    if t_name == "raycast_scene" and vp in ("start", "end"):
                        props[vp] = {
                            "type": ["array", "object"],
                            "anyOf": [
                                {
                                    "type": "array",
                                    "items": {"type": "number"},
                                    "minItems": 3,
                                    "maxItems": 3,
                                },
                                {
                                    "type": "object",
                                    "additionalProperties": False,
                                    "minProperties": 3,
                                    "maxProperties": 3,
                                    "allOf": [
                                        {"oneOf": [{"required": ["x"]}, {"required": ["X"]}]},
                                        {"oneOf": [{"required": ["y"]}, {"required": ["Y"]}]},
                                        {"oneOf": [{"required": ["z"]}, {"required": ["Z"]}]},
                                    ],
                                    "properties": {
                                        "x": {"type": "number"},
                                        "X": {"type": "number"},
                                        "y": {"type": "number"},
                                        "Y": {"type": "number"},
                                        "z": {"type": "number"},
                                        "Z": {"type": "number"},
                                    },
                                },
                            ],
                        }
                    else:
                        props[vp] = {"type": ["array", "object"]}
            required = list(base_schema.get("required") or [])
            if t_name in path_alias_tools:
                props.setdefault("actor_path", {"type": "string"})
                props.setdefault("object_path", {"type": "string"})
            all_of: list[dict[str, Any]] = []
            if t_name in path_alias_tools and (
                "actor_path" in required or "object_path" in required
            ):
                required = [
                    r for r in required if r not in ("actor_path", "object_path")
                ]
                all_of.append(
                    {
                        "anyOf": [
                            {"required": ["actor_path"]},
                            {"required": ["object_path"]},
                        ]
                    }
                )
            if t_name == "set_actor_property":
                props.setdefault("property_name", {"type": "string"})
                props.setdefault("property", {"type": "string"})
                if "property_name" in required or "property" in required:
                    required = [
                        r for r in required if r not in ("property_name", "property")
                    ]
                    all_of.append(
                        {
                            "anyOf": [
                                {"required": ["property_name"]},
                                {"required": ["property"]},
                            ]
                        }
                    )
            if t_name in value_alias_map:
                alias_keys = value_alias_map[t_name]
                alias_schema: dict[str, Any] = (
                    {"type": ["array", "object"]}
                    if t_name in ("set_actor_location", "set_actor_rotation", "set_actor_scale")
                    else {}
                )
                for ak in alias_keys:
                    props.setdefault(ak, dict(alias_schema))
                required = [r for r in required if r not in alias_keys]
                all_of.append(
                    {"anyOf": [{"required": [ak]} for ak in alias_keys]}
                )
            schema: dict[str, Any] = {
                "type": base_schema.get("type", "object"),
                "properties": props,
                "additionalProperties": base_schema.get("additionalProperties", True),
            }
            if required:
                schema["required"] = required
            if all_of:
                schema["allOf"] = all_of
            schemas[t_name] = schema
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
    """对 call_tool 实际执行的工具响应负载应用写后回读压缩（兼容结构体字典快照与向量/标量属性回读）。"""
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
    UE5.8 MCP Tool Search Host：
    - `bEnableToolSearch=True` 时 `tools/list` 仅暴露 4 个元工具；
    - `bEnableToolSearch=False` 时扁平展开 16 个语义子系统全部工具供消融对比；
    - 严禁向 MCP 暴露 `HIDDEN_SYSTEM_TOOLS` 或 `/api/system-tools/`。
    """

    def __init__(
        self,
        orchestrator: HarnessOrchestrator | None = None,
        *,
        adapter: UEEngineAdapter | None = None,
        enable_tool_search: bool = True,
        bEnableToolSearch: bool | None = None,
        tool_search_enabled: bool | None = None,
        config: HarnessConfig | None = None,
        readback_level: ReadbackLevel | None = None,
    ) -> None:
        if bEnableToolSearch is not None:
            resolved_flag = bool(bEnableToolSearch)
        elif tool_search_enabled is not None:
            resolved_flag = bool(tool_search_enabled)
        else:
            resolved_flag = bool(enable_tool_search)

        self.enable_tool_search = resolved_flag
        self.bEnableToolSearch = resolved_flag
        self.readback_level: ReadbackLevel = parse_readback_level(
            readback_level,
            default="full",
        )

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

    def list_toolsets(self) -> dict[str, Any]:
        """元工具 1：返回 16 个语义子系统紧凑索引。"""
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

    def describe_toolsets(self, toolsets: list[str] | tuple[str, ...] | str) -> dict[str, Any]:
        """元工具 2：仅返回请求的子系统及其工具名与简介。"""
        if isinstance(toolsets, str):
            requested = [toolsets]
        elif isinstance(toolsets, (list, tuple)) and all(isinstance(ts, str) for ts in toolsets):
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

    def describe_tools(self, tools: list[str] | tuple[str, ...] | str) -> dict[str, Any]:
        """元工具 3：返回指定工具的完整 JSON inputSchema。"""
        if isinstance(tools, str):
            requested = [tools]
        elif isinstance(tools, (list, tuple)) and all(isinstance(t, str) for t in tools):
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
                "serverInfo": {"name": "UE5AgentHarnessMCP", "version": "0.1.0"},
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
                    "error": {"code": -32602, "message": "Invalid params: 'params' must be an object."},
                }
            tool_name = params.get("name", "")
            if not isinstance(tool_name, str) or not tool_name.strip():
                return {
                    "jsonrpc": "2.0",
                    "id": rpc_id,
                    "error": {"code": -32602, "message": "Invalid params: 'name' must be a non-empty string."},
                }
            tool_args = params.get("arguments")
            if tool_args is None:
                tool_args = {}
            elif not isinstance(tool_args, dict):
                return {
                    "jsonrpc": "2.0",
                    "id": rpc_id,
                    "error": {"code": -32602, "message": "Invalid params: 'arguments' must be an object."},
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
                        "message": str(result["error"].get("message") or "Invalid params"),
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
