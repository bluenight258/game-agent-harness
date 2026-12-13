"""Godot Agent Harness 全局默认配置与安全边界常量（共享安全与阈值常量自 gah_core.config 显式导入）。"""

from __future__ import annotations

from dataclasses import dataclass, field
import os
import sys
from typing import Literal

from gah_core.config import (
    ALLOWED_LOOPBACK_HOST,
    BANNED_LOCAL_HOSTS,
    BATCH_HOMOGENEOUS_THRESHOLD,
    CIRCUIT_BREAKER_FAILURE_THRESHOLD,
    DEFAULT_TIMEOUT_FLOOR_S,
    DESTRUCTIVE_ASSET_COUNT_THRESHOLD,
    HEAVY_TIMEOUT_FLOOR_S,
)
from godot_harness.models import BudgetConfig

HOST_PYTHON_EXE = os.environ.get("GAH_PYTHON", "").strip().strip('"') or sys.executable or "python"

DEFAULT_ENDPOINTS: dict[str, str] = {
    "mcp": "http://127.0.0.1:8776/mcp",
    "workbench": "http://127.0.0.1:8776",
    "godot_http": "http://127.0.0.1:19090",
    "godot_ws": "ws://127.0.0.1:19091",
    "system_tools": "http://127.0.0.1:8775/api/system-tools/",
}

PROTECTED_HARNESS_ADDON_PREFIX = "res://addons/godot_agent_harness/"

SOURCE_CODE_EXTENSIONS = frozenset(
    {".gd", ".cs", ".gdshader", ".gdshaderinc", ".tscn", ".tres"}
)
DESTRUCTIVE_CONFIG_FILES = frozenset({"project.godot", "export_presets.cfg"})
DESTRUCTIVE_CONFIG_EXTENSIONS = frozenset({".cfg", ".import"})
DESTRUCTIVE_INTERNAL_DIRS = frozenset({".godot"})


@dataclass(frozen=True, slots=True)
class HarnessConfig:
    """Godot Harness 控制核心运行时不可变配置。"""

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
