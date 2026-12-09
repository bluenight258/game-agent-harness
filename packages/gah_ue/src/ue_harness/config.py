"""UE5 AI Agent Harness 全局默认配置与边界常量（共享安全与阈值常量自 gah_core.config 显式导入）。"""

from __future__ import annotations

from dataclasses import dataclass, field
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
from ue_harness.models import BudgetConfig

HOST_PYTHON_EXE = r".\.venv\Scripts\python.exe"
UE_ROOT = r"C:\UE58"
UE_CMD_EXE = r"C:\UE58\Engine\Binaries\Win64\UnrealEditor-Cmd.exe"
UE_PYTHON_EXE = r"C:\UE58\Engine\Binaries\ThirdParty\Python3\Win64\python.exe"

DEFAULT_ENDPOINTS: dict[str, str] = {
    "mcp": "http://127.0.0.1:8000/mcp",
    "remote_control_http": "http://127.0.0.1:30010",
    "remote_control_ws": "ws://127.0.0.1:30020",
    "python_exec_tcp": "127.0.0.1:6776",
    "python_multicast_group": "239.0.0.1:6766",
    "system_tools": "http://127.0.0.1:8765/api/system-tools/",
}

ALLOWED_SOURCE_SUBDIR = "Source"
SOURCE_CODE_EXTENSIONS = frozenset(
    {".cpp", ".h", ".hpp", ".c", ".cc", ".cxx", ".cs", ".inl", ".ush", ".usf"}
)
DESTRUCTIVE_CONFIG_EXTENSIONS = frozenset({".ini", ".uproject"})


@dataclass(frozen=True, slots=True)
class HarnessConfig:
    """UE5 Harness 控制核心运行时不可变配置。"""

    project_root: str = "."
    ue_root: str = UE_ROOT
    budget: BudgetConfig = field(default_factory=BudgetConfig)
    scheduler_collision_policy: Literal["SERIALIZE", "REJECT"] = "SERIALIZE"
    batch_threshold: int = BATCH_HOMOGENEOUS_THRESHOLD
    destructive_asset_threshold: int = DESTRUCTIVE_ASSET_COUNT_THRESHOLD
    strict_tool_registry: bool = False
