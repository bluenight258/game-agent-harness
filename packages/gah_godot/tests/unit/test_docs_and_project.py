"""M1 verification tests for packaging, R1 research, documentation, and Godot 4.x sample project."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SANDBOX_DIR = REPO_ROOT / "godot_project" / "HarnessSandbox"

EXPECTED_META_TOOLS = (
    "list_toolsets",
    "describe_toolsets",
    "describe_tools",
    "call_tool",
)

EXPECTED_TOOLSETS: dict[str, tuple[str, ...]] = {
    "scene_3d": (
        "spawn_node_3d",
        "set_node_3d_transform",
        "create_csg_node",
        "build_csg_boolean",
        "set_node_property",
        "batch_spawn_nodes_3d",
        "get_scene_tree",
    ),
    "scene_2d": (
        "spawn_node_2d",
        "set_node_2d_transform",
        "create_polygon_2d",
        "set_tilemap_cells",
        "create_collision_2d",
        "batch_spawn_nodes_2d",
    ),
    "materials_shaders": (
        "create_material_3d",
        "set_material_parameter",
        "apply_semantic_blockout_colors",
        "create_canvas_material_2d",
    ),
    "resources_fs": (
        "find_resources",
        "save_resource",
        "delete_resources",
        "validate_res_path",
    ),
    "lighting_env_3d": (
        "set_light_3d",
        "update_world_environment",
        "setup_sky_3d",
    ),
    "lighting_2d": (
        "set_light_2d",
        "create_canvas_modulate",
    ),
    "physics_navigation": (
        "set_collision_layer_mask",
        "raycast_3d",
        "raycast_2d",
        "bake_navigation_mesh",
    ),
    "gdscript_exec": (
        "execute_gdscript",
        "eval_gdscript_expr",
        "write_gdscript",
        "validate_gdscript_syntax",
    ),
    "animation_tween": (
        "create_animation_player",
        "add_animation_track",
        "play_animation",
    ),
    "scene_io": (
        "open_scene",
        "save_scene",
        "get_state",
        "undo",
        "redo",
    ),
    "playtest_control": (
        "start_playtest",
        "stop_playtest",
        "query_playtest_state",
    ),
    "visual_qa": (
        "capture_viewport_png",
        "capture_orbit_turntable",
        "inspect_frame_luma",
    ),
    "bidirectional_sync": (
        "probe_godot_scene",
        "compute_sync_diff",
        "apply_sync_merge",
    ),
    "project_validation": (
        "run_godot_headless_check",
        "audit_scene_conventions",
        "run_godot_tests",
    ),
    "diagnostics_logs": (
        "query_editor_logs",
        "get_script_diagnostics",
    ),
    "bridge_control": (
        "probe_endpoint",
        "get_godot_capabilities",
    ),
}

EXPECTED_HIDDEN_SYSTEM_TOOLS = (
    "health",
    "acquire_lease",
    "release_lease",
    "tasks_snapshot",
    "log_tail",
)

EXPECTED_R1_PROJECTS = (
    ("Coding-Solo/godot-mcp", "https://github.com/Coding-Solo/godot-mcp"),
    ("tomyud1/godot-mcp", "https://github.com/tomyud1/godot-mcp"),
    ("IvanMurzak/Godot-MCP", "https://github.com/IvanMurzak/Godot-MCP"),
    ("NPGameDev/godot-mcp-toolkit", "https://github.com/NPGameDev/godot-mcp-toolkit"),
    ("BradyStephenson/godot-mcp", "https://github.com/BradyStephenson/godot-mcp"),
    ("unxsist/godot-ai-chat", "https://github.com/unxsist/godot-ai-chat"),
    ("FlamxGames/godot-ai-assistant-hub", "https://github.com/FlamxGames/godot-ai-assistant-hub"),
    ("aigengame/godot-agent", "https://github.com/aigengame/godot-agent"),
    ("SDCalvo/godot-llm-agent-framework", "https://github.com/SDCalvo/godot-llm-agent-framework"),
)

DEPRECATED_GODOT3_PATTERNS = (
    re.compile(r"\bTileMap\b(?!Layer)"),
    re.compile(r"\bSpatial\b"),
    re.compile(r"\bKinematicBody(?:2D)?\b"),
    re.compile(r"\byield\s*\("),
    re.compile(r"\bmove_and_slide\s*\([^)]+\)"),
)


def test_pyproject_and_repo_metadata() -> None:
    pyproject_path = REPO_ROOT / "pyproject.toml"
    assert pyproject_path.is_file()
    data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))

    project = data["project"]
    assert project["name"] == "gah-godot"
    assert ">=3.11" in project["requires-python"]

    all_deps: list[str] = list(project.get("dependencies", []))
    for extra_deps in project.get("optional-dependencies", {}).values():
        all_deps.extend(extra_deps)
    joined_deps = "\n".join(all_deps).lower()

    for expected_pkg in ("flask", "requests", "aiohttp", "jsonschema", "pyyaml", "pillow", "numpy", "pyside6"):
        assert expected_pkg in joined_deps, f"Missing expected dependency: {expected_pkg}"

    for forbidden_pkg in ("fastapi", "uvicorn", "websockets"):
        assert forbidden_pkg not in joined_deps, f"Forbidden uninstalled dependency found: {forbidden_pkg}"

    pytest_cfg = data["tool"]["pytest"]["ini_options"]
    assert pytest_cfg["testpaths"] == ["tests"]
    assert pytest_cfg["pythonpath"] == ["src", "../gah_core/src"]

    gitignore_text = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8")
    for pattern in (".godot/", "__pycache__/", "*.pyc", ".pytest_cache/", "evals/results/*.json", "!evals/results/.gitkeep"):
        assert pattern in gitignore_text

    license_text = (REPO_ROOT / "LICENSE").read_text(encoding="utf-8")
    assert "MIT License" in license_text


def test_research_comparison_contains_all_9_projects() -> None:
    report_path = REPO_ROOT / "docs" / "research_comparison.md"
    assert report_path.is_file()
    content = report_path.read_text(encoding="utf-8")

    for name, url in EXPECTED_R1_PROJECTS:
        assert name in content, f"Missing R1 project name: {name}"
        assert url in content, f"Missing R1 project URL: {url}"

    for key_term in ("L1", "L2A", "L2B", "L3", "L4", "Tool Search", "EditorPlugin", "19090", "19091"):
        assert key_term in content


def test_bilingual_readmes_and_core_docs() -> None:
    readme_zh = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    readme_en = (REPO_ROOT / "README_EN.md").read_text(encoding="utf-8")
    quickstart = (REPO_ROOT / "docs" / "quickstart.md").read_text(encoding="utf-8")
    architecture = (REPO_ROOT / "docs" / "architecture.md").read_text(encoding="utf-8")
    gotchas = (REPO_ROOT / "docs" / "godot_gotchas.md").read_text(encoding="utf-8")

    for doc in (readme_zh, readme_en):
        assert "Agent = Model + Harness" in doc
        assert "Tool Search" in doc
        assert "19090" in doc and "19091" in doc
        assert "Sim" in doc
        assert "docs/research_comparison.md" in doc
        assert "run_reproducible_evals.py" in doc
        assert "run_dual_track_benchmark.py" in doc

    assert "127.0.0.1:8776" in quickstart
    assert "--headless-server" in quickstart
    assert "Sim" in quickstart and "Live" in quickstart

    for arch_token in ("SchemaValidator", "RiskGate", "BudgetGuard", "SerialDispatcher", "TransactionMiddleware", "8775", "19090", "19091", "Y-down", "Y-up"):
        assert arch_token in architecture

    for gotcha_token in ("TCPServer", "frame_post_draw", "TileMapLayer", "EditorUndoRedoManager", "HEADLESS_RENDERING_UNAVAILABLE"):
        assert gotcha_token in gotchas


def test_tools_catalog_zh_covers_16_toolsets_and_58_tools() -> None:
    catalog_text = (REPO_ROOT / "docs" / "tools_catalog_zh.md").read_text(encoding="utf-8")

    assert len(EXPECTED_TOOLSETS) == 16
    all_tools = [tool for tools in EXPECTED_TOOLSETS.values() for tool in tools]
    assert len(all_tools) == 58

    for meta_tool in EXPECTED_META_TOOLS:
        assert f"`{meta_tool}`" in catalog_text, f"Missing meta-tool in catalog: {meta_tool}"

    for toolset_name, tools in EXPECTED_TOOLSETS.items():
        assert f"`{toolset_name}`" in catalog_text, f"Missing toolset in catalog: {toolset_name}"
        for tool_name in tools:
            assert f"`{tool_name}`" in catalog_text, f"Missing tool in catalog: {tool_name}"

    for hidden_tool in EXPECTED_HIDDEN_SYSTEM_TOOLS:
        assert f"`{hidden_tool}`" in catalog_text, f"Missing hidden system tool note: {hidden_tool}"
    assert "127.0.0.1:8775/api/system-tools/" in catalog_text

    # Verify zero parameter-name drift against tool_search.py CANONICAL_TOOLSETS when available
    tool_search_path = REPO_ROOT / "src" / "godot_harness" / "mcp_host" / "tool_search.py"
    if tool_search_path.is_file():
        from godot_harness.mcp_host.tool_search import CANONICAL_TOOLSETS

        row_by_tool: dict[str, str] = {}
        for line in catalog_text.splitlines():
            m = re.match(r"^\|\s*`([^`]+)`\s*\|", line)
            if m:
                row_by_tool[m.group(1)] = line

        for ts_name, ts_info in CANONICAL_TOOLSETS.items():
            for tool_def in ts_info["tools"]:
                t_name = tool_def["name"]
                assert t_name in row_by_tool, f"Missing table row for tool {t_name} ({ts_name})"
                row = row_by_tool[t_name]
                for prop_name in tool_def["inputSchema"].get("properties", {}):
                    assert f"`{prop_name}`" in row, (
                        f"Parameter '{prop_name}' of tool '{t_name}' missing from docs/tools_catalog_zh.md row: {row}"
                    )


def test_godot_project_config_and_plugin_enabled() -> None:
    project_file = SANDBOX_DIR / "project.godot"
    assert project_file.is_file()
    content = project_file.read_text(encoding="utf-8")

    assert "config_version=5" in content
    assert 'run/main_scene="res://scenes/demo_3d.tscn"' in content
    assert "[editor_plugins]" in content
    assert 'enabled=PackedStringArray("res://addons/godot_agent_harness/plugin.cfg")' in content


def test_godot_scenes_and_scripts_are_valid_godot4() -> None:
    demo_3d_path = SANDBOX_DIR / "scenes" / "demo_3d.tscn"
    demo_2d_path = SANDBOX_DIR / "scenes" / "demo_2d.tscn"
    script_3d_path = SANDBOX_DIR / "scripts" / "demo_player_3d.gd"
    script_2d_path = SANDBOX_DIR / "scripts" / "demo_player_2d.gd"

    for path in (demo_3d_path, demo_2d_path, script_3d_path, script_2d_path):
        assert path.is_file(), f"Missing Godot sample file: {path}"

    demo_3d = demo_3d_path.read_text(encoding="utf-8")
    demo_2d = demo_2d_path.read_text(encoding="utf-8")
    script_3d = script_3d_path.read_text(encoding="utf-8")
    script_2d = script_2d_path.read_text(encoding="utf-8")

    for scene_text in (demo_3d, demo_2d):
        header_match = re.match(r"\[gd_scene load_steps=(\d+) format=3\]", scene_text)
        assert header_match is not None, "Invalid Godot 4 .tscn header"
        declared_steps = int(header_match.group(1))
        ext_count = len(re.findall(r"^\[ext_resource\b", scene_text, flags=re.MULTILINE))
        sub_count = len(re.findall(r"^\[sub_resource\b", scene_text, flags=re.MULTILINE))
        assert declared_steps == 1 + ext_count + sub_count

    for required_3d in ('type="Node3D"', 'type="DirectionalLight3D"', 'type="WorldEnvironment"', 'type="Camera3D"', 'type="CSGBox3D"', 'type="CharacterBody3D"', "res://scripts/demo_player_3d.gd"):
        assert required_3d in demo_3d

    for required_2d in ('type="Node2D"', 'type="Camera2D"', 'type="StaticBody2D"', 'type="CollisionShape2D"', 'type="Polygon2D"', 'type="CharacterBody2D"', 'type="PointLight2D"', "res://scripts/demo_player_2d.gd"):
        assert required_2d in demo_2d

    assert "extends CharacterBody3D" in script_3d
    assert "move_and_slide()" in script_3d
    assert "extends CharacterBody2D" in script_2d
    assert "move_and_slide()" in script_2d

    for label, text in (("demo_3d.tscn", demo_3d), ("demo_2d.tscn", demo_2d), ("demo_player_3d.gd", script_3d), ("demo_player_2d.gd", script_2d)):
        for pattern in DEPRECATED_GODOT3_PATTERNS:
            assert pattern.search(text) is None, f"Deprecated Godot 3 API matched {pattern.pattern} in {label}"
