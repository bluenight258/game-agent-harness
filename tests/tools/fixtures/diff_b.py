"""模块比较工具测试夹具 B（模拟 Godot 侧模块）。"""

from __future__ import annotations

from dataclasses import dataclass


class Same:
    """Godot 侧完全不同的类文档字符串。"""

    def load(self) -> object:
        """Godot 侧完全不同的方法文档字符串。"""
        from godot_harness.x import y

        return y()


@dataclass
class Changed:
    """字段默认值在两边不同的数据类。"""

    threshold: int = 10


class OnlyB:
    """仅存在于模块 B 的顶层类。"""
