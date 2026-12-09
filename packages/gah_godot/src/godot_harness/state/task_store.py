"""兼容层：实现已迁至 gah_core.state.task_store，此处把旧导入路径指向同一个模块对象。"""

from __future__ import annotations

import sys

from gah_core.state.task_store import (
    VALID_STATUSES,
    TaskStore,
)
import gah_core.state.task_store as _impl

sys.modules[__name__] = _impl
