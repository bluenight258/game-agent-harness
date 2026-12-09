"""Godot 4.x 统一引擎抽象适配器契约 (`GodotEngineAdapter`)。"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Literal

from godot_harness.models import (
    AdapterResult,
    EngineRuntimeState,
    HealthStatus,
    SaveResult,
)


class GodotEngineAdapter(ABC):
    """Godot 4.x 三轨后端抽象基类（Pure Python Sim / Headless CLI / Live EditorPlugin）。"""

    @abstractmethod
    def connect(self) -> HealthStatus:
        """建立并验证与 Godot 引擎实例（或仿真后端）的连接。"""

    @abstractmethod
    def get_state(self) -> EngineRuntimeState:
        """获取当前 Playtest 状态、打开场景、脏场景列表与活跃事务 ID。"""

    @abstractmethod
    def execute_serial(
        self, action: str, params: dict[str, Any], timeout_s: float
    ) -> AdapterResult:
        """在 Godot 主线程（或串行调度上下文）同步执行单次动作。"""

    @abstractmethod
    def read_property(self, node_path: str, property_name: str) -> Any:
        """读取节点属性、`__node_snapshot__` 或 `__file_sha256__`。"""

    @abstractmethod
    def begin_transaction(self, label: str) -> str:
        """开启事务并记录内存前态快照，返回事务 ID。"""

    @abstractmethod
    def end_transaction(self, tx_id: str, commit: bool) -> None:
        """提交事务（写入 Undo 栈）或回滚还原内存快照。"""

    @abstractmethod
    def save_scene(self, scene_path: str | None = None) -> SaveResult:
        """持久化保存当前或指定 `.tscn` 场景（Playtest 活跃态需拦截）。"""

    @abstractmethod
    def save_resources(self, resource_paths: list[str]) -> SaveResult:
        """持久化保存指定 `res://` 资源路径列表。"""

    @abstractmethod
    def query_node_lock(self, node_path: str) -> str:
        """查询节点分层锁状态：`"editable" | "protected" | "locked"`。"""

    @abstractmethod
    def capture_viewport(
        self,
        *,
        dimension: Literal["2d", "3d"] = "3d",
        camera_pose: dict[str, Any] | None = None,
        width: int = 960,
        height: int = 540,
    ) -> bytes:
        """捕获 2D 或 3D 视口 PNG 字节流；Headless Dummy 驱动抛出 `HeadlessRenderingUnavailableError`。"""

    @abstractmethod
    def probe_scene_nodes(
        self,
        prefix: str,
        *,
        include_untagged: bool = False,
        max_nodes: int = 240,
    ) -> dict[str, Any]:
        """探查场景节点与 `harness_*` 元数据（含复合子节点折叠）。"""
