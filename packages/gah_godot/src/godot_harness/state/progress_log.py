"""兼容层：实现已迁至 gah_core.state.progress_log，此处把旧导入路径指向同一个模块对象。"""

from __future__ import annotations

import sys

from gah_core.state.progress_log import (
    VALID_PROGRESS_EVENTS,
    ProgressLog,
    ProgressLogEntry,
)
import gah_core.state.progress_log as _impl

sys.modules[__name__] = _impl
