"""模块比较工具测试夹具 A（模拟 UE 侧模块）。"""

from __future__ import annotations

from dataclasses import dataclass


class Same:
    """UE 侧类文档字符串，与模块 B 文案不同。"""

    def load(self) -> object:
        """UE 侧方法文档字符串。"""
        from ue_harness.x import y

        return y()


@dataclass
class Changed:
    """字段默认值在两边不同的数据类。"""

    threshold: int = 5


class OnlyA:
    """仅存在于模块 A 的顶层类。"""
