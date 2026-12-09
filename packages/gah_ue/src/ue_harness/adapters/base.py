"""UE5 引擎抽象适配器契约 (`UEEngineAdapter`)。"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Literal

from ue_harness.models import (
    AdapterResult,
    CheckoutResult,
    EngineRuntimeState,
    HealthStatus,
    SaveResult,
    SourceControlState,
)


class UEEngineAdapter(ABC):
    """UE5 引擎多路由桥接抽象基类（仿真 / 无头命令行 / 在线 MCP）。"""

    @abstractmethod
    def connect(self) -> HealthStatus:
        """建立并验证与 UE 引擎实例的连接。"""

    @abstractmethod
    def get_state(self) -> EngineRuntimeState:
        """获取当前编辑器/PIE 运行态、打开关卡与脏包列表。"""

    @abstractmethod
    def execute_serial(
        self, action: str, params: dict[str, Any], timeout_s: float
    ) -> AdapterResult:
        """在 UE Game Thread 上串行执行单次动作。"""

    @abstractmethod
    def read_property(self, object_path: str, property_name: str) -> Any:
        """读取目标对象属性（PIE 活跃态需正确处理 UEDPIE_X_ 前缀）。"""

    @abstractmethod
    def begin_transaction(self, label: str) -> str:
        """开启编辑器 Undo 事务并返回事务 ID。"""

    @abstractmethod
    def end_transaction(self, tx_id: str, commit: bool) -> None:
        """提交或回滚指定 Undo 事务。"""

    @abstractmethod
    def modify_object(self, object_path: str) -> bool:
        """在修改属性前显式调用对象 Modify() 记录快照并标脏。"""

    @abstractmethod
    def save_assets(self, asset_paths: list[str]) -> SaveResult:
        """持久化保存指定资产包列表。"""

    @abstractmethod
    def save_current_level(self) -> SaveResult:
        """持久化保存当前打开关卡。"""

    @abstractmethod
    def query_source_control(self, paths: list[str]) -> dict[str, SourceControlState]:
        """批量查询资产与 OFPA 文件的 Source Control 锁定状态。"""

    @abstractmethod
    def checkout_or_add(self, paths: list[str]) -> CheckoutResult:
        """检出已入库资产或标记新增资产。"""

    @abstractmethod
    def serialize_blueprint(
        self,
        asset_path: str,
        depth: Literal["Minimal", "Standard", "Extended", "Complete"],
        max_nodes: int = 5000,
    ) -> dict[str, Any]:
        """按四级深度与节点上限序列化蓝图资产结构。"""
