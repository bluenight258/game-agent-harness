"""Godot Agent Harness 全局默认配置与安全边界常量。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from godot_harness.models import BudgetConfig

HOST_PYTHON_EXE = r"python"

ALLOWED_LOOPBACK_HOST = "127.0.0.1"
BANNED_LOCAL_HOSTS = frozenset({"localhost", "::1", "[::1]", "0.0.0.0"})

DEFAULT_ENDPOINTS: dict[str, str] = {
    "mcp": "http://127.0.0.1:8776/mcp",
    "workbench": "http://127.0.0.1:8776",
    "godot_http": "http://127.0.0.1:19090",
    "godot_ws": "ws://127.0.0.1:19091",
    "system_tools": "http://127.0.0.1:8775/api/system-tools/",
}

DEFAULT_TIMEOUT_FLOOR_S = 30.0
HEAVY_TIMEOUT_FLOOR_S = 120.0
CIRCUIT_BREAKER_FAILURE_THRESHOLD = 3
BATCH_HOMOGENEOUS_THRESHOLD = 5
DESTRUCTIVE_ASSET_COUNT_THRESHOLD = 10

PROTECTED_HARNESS_ADDON_PREFIX = "res://addons/godot_agent_harness/"

SOURCE_CODE_EXTENSIONS = frozenset(
    {".gd", ".cs", ".gdshader", ".gdshaderinc", ".tscn", ".tres"}
)
DESTRUCTIVE_CONFIG_FILES = frozenset({"project.godot", "export_presets.cfg"})
DESTRUCTIVE_CONFIG_EXTENSIONS = frozenset({".cfg", ".import"})
DESTRUCTIVE_INTERNAL_DIRS = frozenset({".godot"})


@dataclass(frozen=True, slots=True)
class HarnessConfig:
    """Harness 控制核心运行时不可变配置。"""

    project_root: str = "."
    godot_project_dir: str = "godot_project/HarnessSandbox"
    godot_bin: str | None = None
    godot_http_port: int = 19090
    godot_ws_port: int = 19091
    system_tools_port: int = 8775
    workbench_port: int = 8776
    budget: BudgetConfig = field(default_factory=BudgetConfig)
    scheduler_collision_policy: Literal["SERIALIZE", "REJECT"] = "SERIALIZE"
    batch_threshold: int = BATCH_HOMOGENEOUS_THRESHOLD
    destructive_asset_threshold: int = DESTRUCTIVE_ASSET_COUNT_THRESHOLD
    strict_tool_registry: bool = False
