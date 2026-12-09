"""Godot 4.x 三轨统一后端适配器导出入口。"""

from godot_harness.adapters.base import GodotEngineAdapter
from godot_harness.adapters.godot_headless import GodotHeadlessAdapter
from godot_harness.adapters.godot_live_bridge import (
    GodotLiveBridgeAdapter,
    validate_loopback_endpoint,
)
from godot_harness.adapters.godot_probe import (
    GodotProbeResult,
    probe_godot_binary,
    terminate_process_tree,
)
from godot_harness.adapters.sim_adapter import SimGodotAdapter

__all__ = [
    "GodotEngineAdapter",
    "GodotHeadlessAdapter",
    "GodotLiveBridgeAdapter",
    "GodotProbeResult",
    "SimGodotAdapter",
    "probe_godot_binary",
    "terminate_process_tree",
    "validate_loopback_endpoint",
]
